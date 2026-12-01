"""Synthetic tests for the opt-in TypeSafe Jev decision provider."""
from __future__ import annotations

import json
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from analytics.analyzer import AnalysisCancelled, Cancellation
from analytics.privacy import REDACTION_VERSION
from analytics.providers.decision import (
    OPENCODE_DEFAULT_JEV_MODEL,
    OPENCODE_GO_JEV_ENDPOINT,
    OPENCODE_INFERENCE_JEV_ENDPOINT,
    OPENCODE_ZEN_JEV_ENDPOINT,
    QUESTION_VERSION,
    DecisionAuthenticationError,
    DecisionBudget,
    DecisionBudgetExceeded,
    DecisionCandidate,
    DecisionConfigurationError,
    DecisionHTTPError,
    DecisionProviderDisabled,
    DecisionQuestion,
    DecisionRelation,
    DecisionRequestError,
    DecisionResponseError,
    DecisionStatus,
    DecisionTimeout,
    MockDecisionProvider,
    TypeSafeJevProvider,
    create_jev_provider,
    evaluate_decision,
)
from analytics.providers.generation import OPENCODE_API_KEY_ENV, TokenUsage

QUESTIONS = (
    DecisionQuestion.same_event,
    DecisionQuestion.equivalent_claims,
    DecisionQuestion.new_material_claim,
    DecisionQuestion.contradiction,
)
VALUES = {
    DecisionQuestion.same_event: 0.95,
    DecisionQuestion.equivalent_claims: 0.95,
    DecisionQuestion.new_material_claim: 0.05,
    DecisionQuestion.contradiction: 0.02,
}


def valid_payload(values=None, *, model="jev-1.14.0", usage=(120, 12)):
    values = VALUES if values is None else values
    payload = {
        "model": model,
        "answers": {
            question.value: {"type": "noul", "noul": values[question]}
            for question in QUESTIONS
        },
    }
    if usage is not None:
        payload["usage"] = {"input_tokens": usage[0], "output_tokens": usage[1]}
    return payload


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = None
        server = self.server
        server.requests.append({"headers": dict(self.headers), "body": body, "raw": raw})
        if server.redirect:
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/")
            self.end_headers()
            return
        if server.delay:
            time.sleep(server.delay)
        if server.responses:
            status, payload, headers = server.responses.pop(0)
        else:
            status, payload, headers = server.status, server.payload, server.headers
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        try:
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, _format, *_args):
        pass


class DecisionProviderTests(unittest.TestCase):
    def setUp(self):
        self.sleeps: list[float] = []

    def start_server(self, payload=None, *, status=200, headers=None, delay=0.0, redirect=False):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        server.daemon_threads = True
        server.requests = []
        server.responses = []
        server.status = status
        server.payload = valid_payload() if payload is None else payload
        server.headers = headers or {}
        server.delay = delay
        server.redirect = redirect
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def stop():
            server.shutdown()
            thread.join(timeout=2)
            server.server_close()

        self.addCleanup(stop)
        endpoint = f"http://127.0.0.1:{server.server_port}/v1/systemone"
        return server, endpoint

    def provider(self, endpoint, **kwargs):
        defaults = {
            "enabled": True,
            "api_key": "test-key",
            "retry_backoff": 0.0,
            "sleep": self.sleeps.append,
        }
        defaults.update(kwargs)
        return TypeSafeJevProvider(endpoint, "jev-latest", **defaults)

    def candidate(self):
        return DecisionCandidate(
            "candidate-local-1",
            "Older: contact a@example.com or https://example.com/x",
            "Newer: call 13800138000 about the plan",
        )

    def test_disabled_provider_requires_opt_in(self):
        provider = TypeSafeJevProvider("http://127.0.0.1:1/v1/systemone")
        with self.assertRaises(DecisionProviderDisabled):
            provider.evaluate(self.candidate(), QUESTIONS)

    def test_missing_api_key_fails_closed_without_network(self):
        server, endpoint = self.start_server()
        provider = self.provider(
            endpoint,
            api_key=None,
            api_key_env="CHATLENS_MISSING_DECISION_KEY",
        )
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(DecisionAuthenticationError):
                provider.evaluate(self.candidate(), QUESTIONS)
        self.assertEqual(server.requests, [])

    def test_successful_request_is_redacted_and_parsed(self):
        server, endpoint = self.start_server()
        provider = self.provider(endpoint)
        response = provider.evaluate(self.candidate(), QUESTIONS)

        self.assertEqual(response.model_id, "jev-1.14.0")
        self.assertEqual(response.usage, TokenUsage(120, 12))
        self.assertEqual(response.answers[DecisionQuestion.equivalent_claims], 0.95)
        self.assertIn(f"questions:{QUESTION_VERSION}", response.diagnostics)
        self.assertIn(f"redaction:{REDACTION_VERSION}", response.diagnostics)

        request = server.requests[0]
        body = request["body"]
        self.assertEqual(body["model"], "jev-latest")
        self.assertEqual(set(body["questions"]), {question.value for question in QUESTIONS})
        self.assertTrue(all(item["type"] == "noul" for item in body["questions"].values()))
        self.assertNotIn("candidate-local-1", json.dumps(body))
        self.assertNotIn("a@example.com", body["state"]["older_message"])
        self.assertNotIn("https://example.com/x", body["state"]["older_message"])
        self.assertNotIn("13800138000", body["state"]["newer_message"])
        self.assertIn("[邮箱]", body["state"]["older_message"])
        self.assertIn("[链接]", body["state"]["older_message"])
        self.assertIn("[电话]", body["state"]["newer_message"])
        self.assertEqual(request["headers"]["Authorization"], "Bearer test-key")

    def test_rate_limit_retry_after_is_respected(self):
        server, endpoint = self.start_server()
        server.responses = [
            (429, {"error": "rate limited"}, {"Retry-After": "1"}),
            (200, valid_payload(), {}),
        ]
        provider = self.provider(endpoint, max_retries=1)
        response = provider.evaluate(self.candidate(), QUESTIONS)

        self.assertEqual(len(server.requests), 2)
        self.assertAlmostEqual(sum(self.sleeps), 1.0)
        self.assertIn("retries:1", response.diagnostics)

    def test_overloaded_is_retried_then_raises(self):
        server, endpoint = self.start_server(
            {"error": "overloaded"},
            status=529,
        )
        provider = self.provider(endpoint, max_retries=1)
        with self.assertRaises(DecisionHTTPError) as caught:
            provider.evaluate(self.candidate(), QUESTIONS)
        self.assertEqual(caught.exception.status, 529)
        self.assertEqual(len(server.requests), 2)

    def test_client_errors_are_not_retried(self):
        server, endpoint = self.start_server({"error": "bad"}, status=400)
        provider = self.provider(endpoint, max_retries=2)
        with self.assertRaises(DecisionHTTPError) as caught:
            provider.evaluate(self.candidate(), QUESTIONS)
        self.assertEqual(caught.exception.status, 400)
        self.assertEqual(len(server.requests), 1)

    def test_malformed_responses_are_typed(self):
        missing = valid_payload()
        del missing["answers"][DecisionQuestion.contradiction.value]
        wrong_type = valid_payload()
        wrong_type["answers"][DecisionQuestion.same_event.value] = {
            "type": "choice",
            "choice": "yes",
        }
        out_of_range = valid_payload({**VALUES, DecisionQuestion.same_event: 1.2})
        no_answers = {"model": "jev-1.14.0", "answers": []}
        cases = [
            ("missing", missing),
            ("wrong-type", wrong_type),
            ("out-of-range", out_of_range),
            ("no-answers", no_answers),
            ("not-json", b"not json"),
        ]
        for name, payload in cases:
            with self.subTest(case=name):
                server, endpoint = self.start_server(payload)
                provider = self.provider(endpoint)
                with self.assertRaises(DecisionResponseError):
                    provider.evaluate(self.candidate(), QUESTIONS)

    def test_provider_failures_become_uncertain(self):
        server, endpoint = self.start_server({"error": "overloaded"}, status=529)
        provider = self.provider(endpoint, max_retries=0)
        evaluation = evaluate_decision(provider, self.candidate(), QUESTIONS)
        self.assertEqual(evaluation.status, DecisionStatus.uncertain)
        self.assertEqual(evaluation.relation, DecisionRelation.uncertain)
        self.assertEqual(evaluation.error_type, "DecisionHTTPError")
        self.assertEqual(dict(evaluation.answers), {})

        timeout_server, timeout_endpoint = self.start_server(delay=0.2)
        timeout_provider = self.provider(timeout_endpoint, timeout=0.05)
        timeout_evaluation = evaluate_decision(timeout_provider, self.candidate(), QUESTIONS)
        self.assertEqual(timeout_evaluation.status, DecisionStatus.uncertain)
        self.assertEqual(timeout_evaluation.error_type, "DecisionTimeout")

        malformed_server, malformed_endpoint = self.start_server(
            {"model": "jev-1.14.0", "answers": []}
        )
        malformed_evaluation = evaluate_decision(
            self.provider(malformed_endpoint),
            self.candidate(),
            QUESTIONS,
        )
        self.assertEqual(malformed_evaluation.status, DecisionStatus.uncertain)
        self.assertEqual(malformed_evaluation.error_type, "DecisionResponseError")
        self.assertEqual(dict(malformed_evaluation.answers), {})

    def test_cancellation_during_retry_sleep(self):
        server, endpoint = self.start_server()
        server.responses = [
            (429, {"error": "rate limited"}, {"Retry-After": "1"}),
            (200, valid_payload(), {}),
        ]
        cancellation = Cancellation()

        def cancel_on_sleep(seconds):
            self.sleeps.append(seconds)
            cancellation.cancel()

        provider = self.provider(
            endpoint,
            max_retries=1,
            sleep=cancel_on_sleep,
        )
        with self.assertRaises(AnalysisCancelled):
            provider.evaluate(self.candidate(), QUESTIONS, cancellation=cancellation)
        self.assertEqual(len(server.requests), 1)

    def test_budget_caps_calls_and_input_tokens(self):
        server, endpoint = self.start_server()
        budget = DecisionBudget(max_calls=1)
        provider = self.provider(endpoint, budget=budget)
        provider.evaluate(self.candidate(), QUESTIONS)
        with self.assertRaises(DecisionBudgetExceeded):
            provider.evaluate(self.candidate(), QUESTIONS)
        self.assertEqual(len(server.requests), 1)

        tight_server, tight_endpoint = self.start_server()
        tight_provider = self.provider(
            tight_endpoint,
            budget=DecisionBudget(max_input_tokens=1),
        )
        with self.assertRaises(DecisionBudgetExceeded):
            tight_provider.evaluate(self.candidate(), QUESTIONS)
        self.assertEqual(tight_server.requests, [])

    def test_cancellation_prevents_network(self):
        server, endpoint = self.start_server()
        provider = self.provider(endpoint)
        cancellation = Cancellation()
        cancellation.cancel()
        with self.assertRaises(AnalysisCancelled):
            provider.evaluate(self.candidate(), QUESTIONS, cancellation=cancellation)
        self.assertEqual(server.requests, [])

    def test_request_and_response_size_limits(self):
        server, endpoint = self.start_server()
        request_limited = self.provider(endpoint, max_request_bytes=10)
        with self.assertRaises(DecisionRequestError):
            request_limited.evaluate(self.candidate(), QUESTIONS)
        self.assertEqual(server.requests, [])

        response_limited = self.provider(endpoint, max_response_bytes=10)
        with self.assertRaises(DecisionResponseError):
            response_limited.evaluate(self.candidate(), QUESTIONS)

    def test_redirect_is_refused(self):
        server, endpoint = self.start_server(redirect=True)
        provider = self.provider(endpoint, max_retries=0)
        with self.assertRaises(DecisionHTTPError) as caught:
            provider.evaluate(self.candidate(), QUESTIONS)
        self.assertEqual(caught.exception.status, 302)
        self.assertEqual(len(server.requests), 1)

    def test_usage_is_estimated_when_missing(self):
        server, endpoint = self.start_server(valid_payload(usage=None))
        provider = self.provider(endpoint)
        response = provider.evaluate(self.candidate(), QUESTIONS)
        self.assertGreater(response.usage.input_tokens, 0)
        self.assertEqual(response.usage.output_tokens, 0)
        self.assertIn("usage_estimated", response.diagnostics)

    def test_capabilities(self):
        provider = TypeSafeJevProvider("http://127.0.0.1:1/v1/systemone")
        capabilities = provider.capabilities()
        self.assertEqual(capabilities.provider_id, "typesafe-jev")
        self.assertEqual(capabilities.model_id, "jev-latest")
        self.assertEqual(capabilities.supported_questions, frozenset(DecisionQuestion))
        self.assertFalse(capabilities.supports_vision)

    def test_configuration_validation(self):
        for kwargs in (
            {"endpoint": "http://example.com/v1/systemone"},
            {"endpoint": "https://user:pass@example.com/v1/systemone"},
            {"timeout": 0},
            {"max_retries": 11},
            {"max_snippet_chars": 0},
            {"redaction_terms": "name"},
            {"sleep": None},
            {"provider_id": ""},
            {"session_id": "bad\nheader"},
            {"extra_headers": {"Authorization": "Bearer hijack"}},
            {"extra_headers": {"x-opencode-session": "dup"}, "session_id": "s1"},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(DecisionConfigurationError):
                    TypeSafeJevProvider(**kwargs)

    def test_opencode_profiles_and_gateway_compatibility(self):
        for profile, expected_endpoint, expected_provider_id in (
            ("opencode-go", OPENCODE_GO_JEV_ENDPOINT, "opencode-go-jev"),
            ("opencode_go", OPENCODE_GO_JEV_ENDPOINT, "opencode-go-jev"),
            ("opencode-zen", OPENCODE_ZEN_JEV_ENDPOINT, "opencode-zen-jev"),
            ("opencode-console", OPENCODE_INFERENCE_JEV_ENDPOINT, "opencode-console-jev"),
        ):
            with self.subTest(profile=profile):
                built = create_jev_provider(profile)
                self.assertEqual(built.provider_id, expected_provider_id)
                self.assertEqual(built.model_id, OPENCODE_DEFAULT_JEV_MODEL)
                self.assertEqual(built._endpoint, expected_endpoint)
                self.assertEqual(built._api_key_env, OPENCODE_API_KEY_ENV)
                self.assertEqual(built.endpoint_host, "opencode.ai")
                self.assertFalse(built.enabled)

        with self.assertRaises(DecisionConfigurationError):
            create_jev_provider("custom")
        with self.assertRaises(DecisionConfigurationError):
            create_jev_provider("unknown-profile")

        gateway_payload = {
            "model": "jev-1.14",
            "answers": {
                question.value: {"noul": VALUES[question]}
                for question in QUESTIONS
            },
            "usage": {"input_tokens": 88},
        }
        server, endpoint = self.start_server(gateway_payload)
        provider = create_jev_provider(
            "opencode-go",
            endpoint=endpoint,
            enabled=True,
            session_id="chatlens-session-1",
            extra_headers={"X-Custom-Gateway": "go"},
        )
        with patch.dict(os.environ, {OPENCODE_API_KEY_ENV: "oc-secret-key"}):
            response = provider.evaluate(self.candidate(), QUESTIONS)
        self.assertEqual(response.provider_id, "opencode-go-jev")
        self.assertEqual(response.model_id, "jev-1.14")
        self.assertEqual(response.usage, TokenUsage(88, 0))
        self.assertNotIn("usage_estimated", response.diagnostics)
        headers = {k.lower(): v for k, v in server.requests[0]["headers"].items()}
        self.assertEqual(headers["authorization"], "Bearer oc-secret-key")
        self.assertEqual(headers["x-opencode-session"], "chatlens-session-1")
        self.assertEqual(headers["x-custom-gateway"], "go")
        self.assertNotIn("oc-secret-key", repr(provider))
        self.assertNotIn("chatlens-session-1", repr(provider))


class MockDecisionProviderTests(unittest.TestCase):
    def candidate(self):
        return DecisionCandidate("candidate-1", "older text", "newer text")

    def test_mock_provider_and_policy(self):
        provider = MockDecisionProvider({"candidate-1": VALUES})
        response = provider.evaluate(self.candidate(), QUESTIONS)
        self.assertEqual(response.answers[DecisionQuestion.same_event], 0.95)
        self.assertEqual(provider.calls, 1)
        evaluation = evaluate_decision(provider, self.candidate(), QUESTIONS)
        self.assertEqual(evaluation.status, DecisionStatus.answered)
        self.assertEqual(evaluation.relation, DecisionRelation.semantic_duplicate)

    def test_mock_failure_is_uncertain(self):
        def fail(_candidate, _questions):
            raise DecisionTimeout("synthetic timeout")

        provider = MockDecisionProvider(responder=fail)
        evaluation = evaluate_decision(provider, self.candidate(), QUESTIONS)
        self.assertEqual(evaluation.status, DecisionStatus.uncertain)
        self.assertEqual(evaluation.relation, DecisionRelation.uncertain)
        self.assertEqual(evaluation.error_type, "DecisionTimeout")

    def test_mock_missing_answers_are_typed(self):
        provider = MockDecisionProvider({})
        with self.assertRaises(DecisionResponseError):
            provider.evaluate(self.candidate(), QUESTIONS)


if __name__ == "__main__":
    unittest.main()
