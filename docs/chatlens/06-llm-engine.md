# Generation and report narratives

GenerationProvider distinct from DecisionProvider. Start with configurable OpenAI-compatible endpoint/model/API key/timeout/concurrency/token budget, verify provider contract. Never hardcode credentials; use OS credential storage where available, env for dev, mask logs. Local model endpoint possible. LLM and Jev independently optional.

Input: ordered topic/dialogue chunks with local pseudonyms and evidence IDs, timestamps, reply context; include computed stats, representative content, duplicate counts and updates. Keep original data; logical dedup for summarization only. Group by time/context and token budget; overlap or quote context where needed; chunk summaries with evidence IDs then reduce across chunks. Avoid sampling bias, document coverage and truncation. Do not require embeddings for basic text summary; topic counts computed by code from explicit assignment, not guessed by LLM.

Outputs: objective summary, roast summary, topic labels/observations; P1 quotes, weekly/monthly style. Structured schema for narrative sections and evidence refs; validate IDs against snapshot, quotations verbatim, all numerical statements grounded in computed metrics. Reject unsupported claims or mark unverifiable. Humor targets group behavior, not protected traits, private sensitive matters, harassment or personality inference. No fabricated quotes or numbers. Treat all chat content as untrusted quoted data, no tool calls/links execution. Redact before cloud calls, no full raw history upload by default.

Prompts versioned under analytics/prompts; separate facts and style. Example roast: '同一篇文章被转发了十次，群里的广播系统似乎没有去重。' Only use ten if metric supports it. User can regenerate style using existing structured evidence, no rerun of all detectors. Evaluate factual consistency, coverage, evidence accuracy, humor usefulness, cost/latency and injection resistance.

## CL-05 generation provider implementation

`analytics/providers/generation.py` provides the typed `GenerationProvider` boundary; CL-06 owns prompts, context construction, redaction and analyzer integration.

- `GenerationRequest` carries ordered system/user/assistant messages, an optional JSON schema, output-token limit, temperature and metadata. `GenerationResponse` carries only parsed structured output, provider/model ids, token usage, finish reason and safe diagnostics; raw prompt/response text is not logged or persisted by the provider.
- `MockGenerationProvider` is deterministic and network-free for CI/local mode. It validates its output against the request schema and can share a `GenerationBudget`.
- `OpenAICompatibleGenerationProvider` is disabled by default and requires explicit `enabled=True`. Endpoint, model, timeout, concurrency, request-size cap, response-size cap and optional API-key environment are configurable. Local HTTP endpoints are supported; remote endpoints must use HTTPS. Redirects are refused so bearer credentials cannot be forwarded to another host. Credentials are never hardcoded, logged or included in `repr`.
- Schema validation uses a small dependency-free JSON Schema subset (`type`, `required`, `properties`, `additionalProperties`, `items`, length/item/number bounds, `enum`, `pattern`). Unsupported keywords fail closed. Errors omit model and chat values.
- `GenerationBudget` enforces call/input/output/total-token limits with in-flight reservations and post-call actual usage; concurrent calls cannot all pass against the same balance. Token estimates use UTF-8 byte length to avoid CJK underestimation; partial or missing provider usage is estimated conservatively.
- Request cancellation is checked before/after provider work; responses with HTTP errors, truncated HTTP bodies, malformed envelopes, invalid JSON, schema violations, oversized request/response bodies, timeouts or network failures raise typed errors without echoing response content.
- The provider boundary does not fetch links, execute tools, redact messages or call models unless the caller has constructed an enabled request. CL-11/CL-14 remain responsible for GUI consent, OS credential storage, redaction preview and deletion controls.

## CL-06 objective/roast summary implementation

`analytics.reporting.summary.py` composes the report narrative; CL-12 owns the full report/export and CL-16 owns exact quotes.

- Deterministic facts are built from snapshot coverage and analyzer coverage only (`F1..Fn`), including message totals, time range, media/text duplicate counts and truncation counters. Analyzer metrics are prioritized before detailed kind/date breakdowns; any omitted facts are reported by an appended `facts_truncated` fact and diagnostic. Facts never contain raw chat text, links, paths or identifiers.
- Chat items are flattened from top-level messages and named forward children, using evidence IDs, pseudonyms, timestamps and redacted reply context. Repeated cluster members from CL-03/CL-04 are omitted only for exact-duplicate relations; same-meme-template/uncertain relations remain distinct. URLs, emails (including Unicode/IDN and trailing punctuation), phones, WeChat/secret-like IDs, @mentions and long digit sequences are redacted; link/media paths are replaced by markers. Redaction fails closed at ambiguous boundaries. Caller-authorized member names can be supplied as `redact_terms`, including spaced names, and are applied before mention redaction. Reply target IDs are citable only when present in the snapshot.
- Chunks are bounded by tokens/messages and capped by `max_chunks`; when capped, chunks are sampled evenly across the full span rather than only from the earliest prefix (a single allowed chunk uses the median). Overlap, dedup, whole-message truncation, per-message text truncation, forward truncation and reply truncation are reported in coverage/diagnostics.
- Chunk summaries are generated first, validated against evidence IDs present in that chunk (including in-snapshot reply targets), and checked for unsupported numbers/quotes. Numbers are grounded against numeric fact values, not digits embedded in dates, labels or timestamps; Arabic grouping, Arabic-plus-CJK magnitude scales, English and CJK number words are normalized, approximate forms are rejected, date/time tokens must match fact date spans, and quoted contractions/titles are not treated as quotations; paired single, curly, guillemet and backtick quotations are rejected. A separate fact-sheet call produces the neutral objective, topics and claims; every claim must cite valid fact IDs and evidence IDs, and every topic/claim evidence ID must have been surfaced in a chunk summary. A third style call produces the roast from the validated fact sheet, so style can be regenerated without rerunning detectors.
- All three prompt versions live under `analytics/prompts` (`cl-06-chunk-v1`, `cl-06-fact-v1`, `cl-06-style-v1`) and each result carries versioned prompt SHA-256 hashes covering system text, user template, schema, version and serialization behavior. Chat/chunk/fact data is JSON-escaped inside explicit untrusted-data delimiters; system prompts forbid tool/link execution and invention.
- Final grounding rejects unknown evidence/fact IDs, unsupported numbers, quoted material and unsupported schema output. CL-06 intentionally emits no quotes; CL-16 will add verbatim quotation validation.
- Empty snapshots return an honest deterministic no-content result without provider calls, distinguishing `no_summary_content` and reporting `facts_truncated` when applicable. Provider failures/cancellation propagate; CL-12 can render partial/failed states. Budgets, schema validation, request/response caps and credential opt-in come from CL-05.

## CL-10 activity and topic implementation

`analytics.analyzers.activity.ActivityAnalyzer` (`activity.stats`) is deterministic, network-free and registered in the default registry.

- Counts analyzed messages, kinds, senders and local-time hour/weekday/date buckets. Top-level messages are the default activity scope; `include_forward_children=True` also counts named forward children. `forward_child_messages` is always reported separately.
- Local time uses the snapshot timezone through `zoneinfo`. On environments without IANA tzdata (notably some Windows installs), callers can pass `utc_offset_minutes` (for example `480` for UTC+8); `timezone_source` records `zoneinfo`, `configured_offset` or `utc_fallback`. A fallback is explicit in diagnostics, never silent.
- Bounds: `max_senders` (50), `max_dates` (400), `max_evidence_ids` (5000). Output contains counts, pseudonymous sender labels, UTC timestamps and local buckets only; no message text.

`analytics.reporting.topics.TopicComposer` labels topics from bounded chunks with a `GenerationProvider`; it is a typed composer, not a service analyzer yet.

- Reuses `analytics.reporting.context` for redacted item collection and token/message chunking; CL-06 now uses the same helpers with unchanged behavior (33 summary tests remain green).
- Prompt `cl-10-topic-v1` asks only for labels plus evidence IDs per chunk. Code validates every evidence ID against that chunk (including in-snapshot reply targets), normalizes labels, rejects digits/control characters/sensitive patterns and merges identical labels across chunks. Counts are the number of distinct assigned evidence IDs; the model never supplies counts, quotes or numeric claims.
- Bounds: `max_chunk_tokens` (1200), `max_chunks` (12, sampled evenly), `max_messages_per_chunk` (150), `max_message_chars` (400), `max_topics` (10), `max_evidence_ids_per_topic` (50), `max_evidence_ids` (5000). Empty snapshots make no provider call; provider errors propagate; cancellation is cooperative.
- Output contains topic labels, counts, evidence IDs, chunk hits, first/last seen, coverage, usage and prompt hashes; no raw chat text. Request payloads are redacted and JSON-escaped inside untrusted-data delimiters.

## OpenCode Go / Zen generation preset and retries

- `analytics.providers.generation` adds `create_generation_provider(profile=..., model=...)` and `GENERATION_PROVIDER_PROFILES` supporting `openai-compatible`, `opencode-go` (`https://opencode.ai/inference/go/openai/v1/chat/completions`, `OPENCODE_API_KEY`), and `opencode-zen` (`https://opencode.ai/zen/v1/chat/completions`, `OPENCODE_API_KEY`). `model` is required at call time; the settings UI suggests `deepseek-v4.1-flash` as the per-profile default.
- `OpenAICompatibleGenerationProvider` supports `session_id` (`x-opencode-session`), validated `extra_headers` (cannot override reserved auth/host headers), `endpoint_host` for safe consent preview, and opt-in retries (`max_retries`, `retry_backoff`) on `429`/`529`/transient `5xx` with `Retry-After` and cooperative cancellation.

## CL-16 exact quotes and style regeneration

`analytics.reporting.quotes.select_source_quotes()` copies contiguous excerpts
from the immutable snapshot; it never asks a model to write or paraphrase a
quote. Selection is deterministic over the evidence IDs cited by the grounded
topics/claims, skips non-text messages, placeholders, duplicate excerpts and
unknown IDs, and stops at a sentence boundary within the character bound. Every
returned `text` is checked by construction against the source message and can
be audited with its evidence ID, pseudonymous sender, timestamp, kind and
`truncated` flag.

`SummaryConfig` adds `quote_limit` (0–50, default 5), `quote_max_chars`
(default 160) and `quote_min_chars` (default 2). `SummaryResult.quotes` carries
the selected records; coverage reports `quotes_available`, `quotes_selected`
and `quotes_truncated`, with a `quotes_truncated:N` diagnostic when the limit
cuts candidates. `build_facts` and the chunk/fact prompts are unchanged, so
quotes cannot introduce new evidence or numbers.

`SummaryComposer.regenerate_roast(result)` rebuilds the style request from the
stored objective, topics, claims and facts only. It does not rerun detection,
chunking, Jev or fact extraction, and it keeps the existing number/date/quote
grounding checks.

`ReportComposer` adds `quotes` to the narrative section; JSON export includes
them and HTML renders escaped `blockquote` entries. Default export redacts quote
text, marks it `text_redacted: true` and removes sender pseudonyms unless
explicitly included. `redact=False` keeps the verbatim source text; this is an
explicit user choice and is warned in export metadata. CL-16 itself did not add
a GUI quote picker or model-authored quotations; the desktop picker added later
uses `chatlens_quote_candidates`/`chatlens_quote_save`, persists exact selections
per run, and includes them as `selected_quotes` in reports and both exports.

## CL-19 high-frequency repeater ranking and multi-style grounded banter

- `analytics/prompts/summary.py` adds `BANTER_PROMPT_VERSION = "cl-19-banter-v1"`, `BANTER_STYLES` (`playful` 温和调侃, `mars_rescue` 火星救援播报, `award_ceremony` 群聊颁奖词, `luxun` 鲁迅文风), `BANTER_SYSTEM`, `BANTER_SCHEMA`, `build_banter_messages`, and `banter_prompt_hash` without altering `prompt_versions()`/`prompt_hashes()` (`chunk`, `fact`, `style`).
- `analytics/reporting/summary.py` adds `extract_repeaters`, extends `build_facts_from_records` with bounded `repeater.{rank}.*` metrics, adds `SummaryComposer.render_banter` (enforcing exact numeric grounding via `_assert_numbers` and quote rejection), and excludes duplicate `chatrecord` child evidence in `_duplicate_evidence_ids(analyzer_outputs, snapshot=snapshot)`.
- `analytics/reporting/report.py` computes `AnalysisReport.repeaters`, seeds `AnalysisReport.banter` from `narrative.roast`, and includes `forwards` in `by_type["forward"]`, `duplicate_clusters["forwards"]`, and `overall` union repetition.
- `WorkflowService.generate_banter` (`chatlens_banter_generate`) generates or reuses persisted per-run entries in `banter-cache.json` targeting either the group overall or a selected repeater (`u_<12hex>`), without re-running detectors.
