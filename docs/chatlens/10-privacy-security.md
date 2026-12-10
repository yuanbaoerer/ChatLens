# Privacy and security

Default local processing and scoped single group/date. User must have appropriate authorization to analyze/export and separately consent to external processing; membership alone does not establish others' consent. UI preview destination, data classes, volume and limits before cloud call; minimize/pseudonymize names, identifiers, contact details, credentials and sensitive text; redact images or keep local. Pseudonymization is not anonymization; warn about residual reidentification risk. No silent model upload, automatic forwarding, scraping beyond local authorized records, or client modification.

Local storage separate analytics workspace, least-privilege file access, safe path resolution, no credentials/raw messages in logs, telemetry, git, CI or release. Protect API keys with OS credential store or environment; no plaintext committed config. Ignore run artifacts, fixtures with real data, database/media/cache/export folders; verify existing ignores before editing. Provide clear deletion controls and retention settings. Export redacted by default; review before sharing. No automatic remote URL fetching. Treat message text/HTML/links as untrusted; escape report, validate paths/URLs, prevent prompt injection and arbitrary code/tool execution. Only typed provider requests with bounded payloads; fail closed when authorization absent.

Tests: no network when disabled, only selected group/time data, no raw IDs or secrets in payload/log, malicious text and HTML, traversal, partial/error and cancellation. Audit upstream updater before distribution: do not silently install upstream builds over fork or impersonate upstream; isolate release/config identity before packaging. Review third-party licenses and dependencies; GPL compliance does not resolve separate data access risks.

## CL-14 privacy/security hardening (WSL scope)

Implemented on branch `feat/cl-14-privacy-security`:

- **Redaction `regex-v6`** adds PEM private-key blocks, `Bearer` tokens, AWS access keys, Google API keys, JWTs and `api_key=`/`access_token=`/`secret_key=` assignments. JWTs are matched before generic domain/link rules so the whole token is removed. Existing URL/email/phone/WeChat/secret/mention tests remain green.
- **Consent scope binding**: `WorkflowService.start()` now rejects options whose `include_forward_children` or `ai_stages` differ from the previewed options. A caller can add `consent=True` at start, but cannot silently expand the data or provider scope after preview; the user must create a new preview.
- **Opt-in enforcement**: disabled decision/generation providers stay out of `available_ai_stages`; preview reports `requested_ai_stages_unavailable`, and start raises `WorkflowUnavailable` without calling the provider.
- **Filesystem isolation**: on POSIX, the analysis workspace and each run directory are created/chmodded `0700`; `analysis-runs.db` and its WAL/SHM sidecars are `0600`. Path-component validation for run IDs and artifact containment remains enforced.
- **Deletion coverage**: tests verify deleting a terminal run removes its workspace artifacts and database row; active-run deletion is still refused.

Evidence: `tests/analytics/test_privacy_security.py` covers secret shapes, redaction version, POSIX modes, traversal, artifact deletion, consent-scope changes and disabled-provider opt-in. Full WSL results are recorded in `09-roadmap.md`.

### Retention settings

`RetentionPolicy(max_age_days, max_runs)` configures local run retention; at least one bound is required. `AnalysisService(..., retention_policy=...)` applies it on startup and after each terminal run, and `purge_retention(policy=None, now=None)` supports explicit purges. Only terminal runs beyond the age/count bounds are deleted; queued/running runs are skipped. Deletion removes the run row and its per-run workspace/artifacts. Source chat data, external exports outside the run workspace, and the shared stage cache are not touched. With no policy, no automatic deletion occurs.

Scheduled retention stores `schedule_hours` (1–168), `last_purge_at` and `next_purge_at` beside the policy in `retention-policy.json` v2. A daemon timer calls the same purge path at the interval, updates the timestamps, reschedules after manual or scheduled purges, resumes overdue schedules after restart, requires at least one policy bound, and is cancelled on bridge close. Existing v1 policy files remain readable and default to scheduled cleanup off. Demo archives fail closed for retention actions and never create or purge the analysis workspace. Failed scheduled purges log only the error type and retry after a bounded 60-second backoff instead of spinning.

Not yet verified or implemented:
- Windows ACL/DPAPI credential storage and Windows-native log destinations; POSIX modes are not Windows ACLs.
- Real provider payload/log inspection with authorized data, live endpoint calls, and Windows native checks.
- GUI retention controls, explicit purge and scheduled interval editing merged in [PR #30](https://github.com/yuanbaoerer/ChatLens/pull/30)/[PR #31](https://github.com/yuanbaoerer/ChatLens/pull/31).

### Desktop provider credentials and poster/report sanitization

- `analytics/provider_config.py` (`ProviderSettingsStore`) persists non-secret `generation` (LLM) and `decision` (Jev) provider preferences in `<workspace>/providers.json` (`0600` on POSIX). On Windows, API keys are encrypted per-user with DPAPI (`CryptProtectData` / `CryptUnprotectData`); on non-Windows hosts without a custom secret protector, GUI-supplied API keys remain in process memory only and are never written in plaintext to disk (`session_only` persistence mode), while environment variables remain supported on all platforms. Opt-in `/models` discovery and connectivity probes (`chatlens_providers_models` / `chatlens_providers_test`) send zero chat data, refuse redirects, and omit unsaved draft keys from disk/errors. Demo archives fail closed before reading or creating workspace provider settings.
- `sanitize_report_for_export` masks `u_<12hex>` member pseudonyms (`member_#N`) across `repeaters`, `banter`, `narrative` and topic labels when `include_member_pseudonyms=False`; masks `group_id`/`group_name` unless `include_group_identity=True`; and redacts text and canonical URLs by default across `png`, `html`, and `json` exports (`png` posters render only sanitized metrics, summary, active banter, top repeaters, and up to 3 redacted/unmasked selected quotes matching the active export options).
