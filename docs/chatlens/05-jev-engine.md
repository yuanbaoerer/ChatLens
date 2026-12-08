# Jev decision provider

Use typed DecisionProvider interface: capability discovery, evaluate(candidate, atomic questions, timeout) -> validated probabilities/scores, diagnostics, model version. Verify actual TypeSafe Jev API contract/model availability/auth/limits from official docs during implementation; do not assume OpenAI-compatible chat endpoint or raw schema. Vision support is optional and must be validated; P0 image detection works without it.

Atomic questions: same event? equivalent informational claims? does newer add material claim? contradiction? (optional) same meme template? Independently evaluate as supported; compose with explicit deterministic policy. Example starting thresholds: duplicate score >=0.90 AND no new/conflicting claim above calibrated veto, 0.60–0.90 uncertain; actual thresholds selected using labeled Chinese data, scores not assumed calibrated. Contradiction or update blocks duplicate auto-merge. Unsupported/malformed responses or timeouts => UNCERTAIN, not unrelated. Store evidence IDs and question/config versions, model scores; no fabricated explanations.

Bound concurrency, retries on transient failures with backoff, timeout, call/budget cap, cancel and opt-in, redact minimal snippets before network. Local rule-only mode, mock provider for CI and LLM-judge comparison. GUI shows model enabled/disabled/error, actual usage and partial results. Do not transmit raw IDs, credentials, full history or images by default. Verify provider compatibility and real endpoint using authorized test data only.

## CL-08 implementation (TypeSafe Jev)

Contract verified from the official TypeSafe documentation on 2026-12-01:

- Endpoint: `POST https://api.typesafe.ai/v1/systemone`; `Authorization: Bearer $TYPESAFE_API_KEY`; model names come from `GET /v1/models`. The current alias `jev-latest` resolves to `jev-1.14.0`; each response reports the versioned model that answered.
- Request: `model`, `state` (string, object or array) and named `questions`. This provider sends a `state` object with redacted older/newer snippets and one `noul` question per atomic question.
- Response: `model`, `answers` keyed by the request's question names, each Noul answer `{"type": "noul", "noul": 0..1}`, plus `usage.input_tokens`/`usage.output_tokens`.
- Limits: 64k tokens per request / 32k per question, 32 MiB body; documented errors 400/401/413/415/422/429/529. Retry 429/529 and transient 5xx (500/502/503/504) with exponential backoff and `Retry-After`; do not retry 4xx request/auth/validation errors.
- Vision/Box questions require the danger-zone header and a vision model. CL-08 sends no images or assets and reports `supports_vision=false`.

`analytics.providers.decision` adds:

- `DecisionProvider` protocol with `capabilities()` and `evaluate(candidate, atomic questions, timeout)`.
- `TypeSafeJevProvider`: opt-in (`enabled=True`), API key from an explicit argument or `TYPESAFE_API_KEY`, bounded concurrency/request/response/snippet size, retries with backoff and `Retry-After`, call/input/total token budget, cooperative cancellation, redirect refusal and no logging of text or keys.
- Atomic questions: same event, equivalent claims, new material claim, contradiction and optional same meme template. All are Nouls; instructions and criteria are versioned in code (`jev-atomic-v1`).
- Privacy: the payload contains only redacted snippets (`redact_text`, plus caller-supplied member terms) and static question text; no local evidence IDs, sender IDs, full history, images or credentials. `candidate_id` stays local.
- `MockDecisionProvider` for CI and local rule-only mode.
- `DecisionPolicy` composes probabilities with explicit thresholds. Defaults follow the design example (duplicate >=0.90, 0.60–0.90 uncertain, new/contradictory veto >=0.60) but are **not calibrated**. `evaluate_decision` returns `UNCERTAIN` for timeouts, HTTP/network errors, malformed or incomplete answers, and policy uncertainty; it never guesses `UNRELATED` on failure.
- WSL tests use a local synthetic HTTP server matching the official contract; no live TypeSafe call is made in CI. A live authorized call with a real key and synthetic or authorized sample remains pending.

## OpenCode Go / OpenCode Zen / Custom Jev gateway support

`analytics.providers.decision` also supports OpenCode and custom System One endpoints through `create_jev_provider(profile=...)` and `JEV_PROVIDER_PROFILES`:

- Presets: `typesafe` (`https://api.typesafe.ai/v1/systemone`, `TYPESAFE_API_KEY`, `jev-latest`), `opencode-go` (`https://opencode.ai/inference/go/systemone/v1/systemone`, `OPENCODE_API_KEY`, `jev-1.14`), `opencode-zen` (`https://opencode.ai/zen/v1/systemone`, `OPENCODE_API_KEY`, `jev-1.14`), `opencode-console` (`https://opencode.ai/inference/systemone/v1/systemone`, `OPENCODE_API_KEY`, `jev-1.14`), and `custom` (caller-supplied HTTPS endpoint).
- Note on OpenCode Go vs Zen: OpenCode Go's standard chat subscription does not always include Jev directly; `opencode-go` allows routing to a user-configured Go/proxy System One endpoint with `x-opencode-session` (`session_id`) and validated `extra_headers` (reserved headers such as `Authorization` cannot be overridden), while `opencode-zen` and `opencode-console` target OpenCode's System One endpoints directly.
- Gateway compatibility: `_extract_noul_answers` accepts both `{"type": "noul", "noul": p}` and `{"noul": p}` (while still rejecting non-noul explicit types), and `_parse_response` accepts `usage` containing `input_tokens` when `output_tokens` is omitted (`0` output tokens).
- `SemanticClusterer` short-circuits remaining candidates on fatal decision errors (`DecisionBudgetExceeded`, `DecisionAuthenticationError`, `DecisionProviderDisabled`) and records `skipped_after_fatal_error` and `decision_stopped:<ErrorType>`.
