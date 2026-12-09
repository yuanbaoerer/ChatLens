# Data model and metrics

Message: source/account scope, group_id, stable message_id, sender pseudonym, sent_at (timezone-aware), kind, text, media_refs, link metadata, forward children, reply_to, local evidence locator. MediaRef: local relative path, mime, content hash, dimensions/frame count when available, status and reason. Keep original local records immutable. Stable ID collision handling and import idempotence required.

AnalysisRun: snapshot_id, selected date/group, analyzer/config versions, model IDs, prompt hashes, stages, coverage, started/finished, errors, artifact paths. Relation: ordered message IDs, relation type, detector/model version, scores (uncalibrated unless evaluated), evidence, review status. Cluster: representative, member IDs, first/last seen in selected range, occurrence counts, unique sender count, relation basis. Report section: data provenance, metric definitions, evidence IDs and limitations.

Metrics: total top-level messages; eligible by type; analyzed by type; missing/unresolved by type; confirmed duplicate occurrences = sum(cluster size - 1) for disjoint duplicate clusters; denominator = eligible successfully analyzed top-level messages of applicable type. Report coverage = analyzed/eligible separately. Do not double count image/link/text flags on one message. Overall rate only across clearly defined eligible union; unresolved counts and uncertain pairs separate. Reuse frequency = all occurrences including representative. Same-event-with-update and same-template relations are not duplicates. Zero denominator = N/A. Timezone shown; first appearance only within available snapshot. Raw IDs never in shared report by default.

## Report schema version and member focus

`REPORT_VERSION` names the composed report schema. Additive report fields bump it; `cl-12-v2` adds `member_focus` plus its truncation flags. Exported JSON carries `report_version`, and the persisted member-focus cache validates both `REPORT_VERSION` and its own cache version before reuse.

Member-focus metrics are defined on top-level messages, not raw forwarded children:

- `selected_top_level_messages`: all top-level messages sent by the selected pseudonyms.
- `selected_analyzed_messages`: selected messages covered by at least one analyzer; cluster owners reported through forwarded child evidence are included.
- `group_repeat_messages`: selected top-level owner messages that appear after another occurrence in an exact duplicate cluster. Forwarded child evidence collapses onto its top-level `chatrecord` owner and counts once per owner.
- `group_duplicate_rate`: `group_repeat_messages / selected_analyzed_messages`; N/A when the denominator is zero.
- `repeated_others_messages`: repeats whose earlier cluster occurrences are all from non-selected senders.
- `repeated_within_selected_messages`: repeats with at least one selected sender earlier in the cluster; includes self-repeat.
- `internal_duplicate_messages`: selected-owner occurrences after the first selected-owner occurrence in a cluster.
- `pairwise_overlap`: only computed for at most 10 selected members, sorted and capped at 30 pairs; `pairwise_skipped` / `pairwise_truncated` report limits.
- `clusters`: the highest-ranked related clusters, capped at 20; `clusters_truncated` reports the limit.
- Evidence samples keep the original child evidence IDs for local drill-down. Export still applies pseudonym masking and URL/config redaction.

## CL-17 incremental stage cache

`Snapshot.snapshot_id` is the content digest produced by `SnapshotBuilder`: identical scope/messages/coverage/diagnostics yields the same ID; an inserted, edited or deleted message changes it. `analytics.cache.analyzer_cache_key()` combines that fingerprint with analyzer ID/version, config version and canonical config, provider/model/prompt identifiers, and a digest of prerequisite stage outputs. Any of those changing produces a different key.

`RunStore` schema v3 adds `stage_cache`, keyed by the full `cache_key` with `INSERT ... ON CONFLICT` for idempotent writes. Entries store the same `AnalysisResult` payload as `run_stages` (output, evidence IDs, diagnostics, artifacts), analyzer metadata, created/last-used times and hit count. `get_stage_cache()` increments hits, drops corrupt JSON, and `prune_stage_cache()` evicts least-recently-used entries beyond `AnalysisService.max_cache_entries` (default 500).

`AnalysisService(cache_enabled=True)` checks the cache before a cacheable stage, validates cached evidence IDs against the current snapshot and records a `cache_hit` stage diagnostic on success. Cache failures are logged and never fail a run; deterministic analyzers run normally on a miss. Cacheable stages must not depend on wall clock, run ID, workspace paths, raw file reads or provider output. CL-17 marks activity, text/link duplicate and the default local embedding retrieval analyzers cacheable; media duplicate analysis, Jev/LLM stages and any analyzer producing artifacts are not cached. Other analyzers can opt in with `Analyzer.cacheable = True` after audit.

Granularity is whole-stage, not per-message. A single edited message invalidates the affected stage's cache key (and downstream prerequisite digests) rather than reusing unchanged message subsets. The cache stores analyzer output only, never snapshot text; normal run deletion does not delete shared cache entries, and cache eviction is LRU-by-count.
