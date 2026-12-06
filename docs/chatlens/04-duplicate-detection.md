# Duplicate detection

L1: SHA-256 bytes for exact media; conservative normalized text hash (Unicode normalization, whitespace; preserve negation, numbers, punctuation where meaningful); canonical URL with known tracking params only, preserve meaningful query/fragment and original. Link title alone not sufficient. Blank placeholders and missing media are not duplicates. Repeated short conversational phrases counted separately from informational redundancy.

L2: static pHash candidate matching with configurable Hamming threshold; use dimension/aspect/visual checks and OCR to detect changed captions. GIF: exact hash and sampled frame hashes with sequence/duration checks; do not collapse animations based on first frame. Different captions/template variants separate. Treat uncertain perceptual matches as candidates, not automatically equivalent.

L3: local text embedding Top-K retrieval, bounded candidates and time window configurable; OCR/image embedding as needed. Evaluate recall including distant repeats. Jev adjudicates semantic equality, same event, new fact and contradiction. No all-pairs remote inference. Exact deterministic matches can bypass model.

Relations: EXACT_DUPLICATE, NEAR_DUPLICATE, SEMANTIC_DUPLICATE, SAME_MEME_TEMPLATE, SAME_EVENT_WITH_UPDATE, CONTRADICTORY, UNRELATED, UNCERTAIN. Direction of new information matters: newer contains claims absent from older; same topic != same event. Preserve discussion context.

Clusters: exact equivalence grouped by key; approximate semantic joins checked against representative and conflict/consistency rules; do not transitively merge similarity edges indiscriminately. Retain edges, rejected/uncertain candidates and counts. Test A~B~C bridge cases, URL variants, changed number/negation, crop/resize, GIF change and missing files.

## CL-03 deterministic implementation (media only)

`media.duplicates` v1 scans top-level messages and nested forward children:

- Exact: readable, non-thumbnail image/emoji/sticker media grouped by SHA-256; when `media_root` is supplied and the file is available, hashes are re-derived from current bytes, otherwise valid snapshot hashes are used. Without `media_root`, post-import file changes cannot be detected. Groups with at least two occurrences and one normalized caption become `exact_duplicate` clusters; caption changes become `same_meme_template` clusters.
- Near: configurable 63-bit AC DCT pHash (`phash_threshold` default 10, 0..63), aspect checks, and GIF/WebP frame-count/sample-sequence/duration checks. Animated media is never compared by its first frame alone; static-vs-animated is excluded.
- Captions: normalized message text (NFKC, whitespace, placeholder labels) distinguishes `near_duplicate` from `same_meme_template`; output emits `caption_variant_count`, not caption hashes. OCR is not part of CL-03; the output records `caption_source: "message_text"`.
- Excluded: unsupported-kind, missing, unsupported, failed, not-requested, thumbnail, no-path, invalid-hash, outside-root and unreadable assets are counted separately and never treated as unique or duplicate evidence. Coverage includes per-kind counters, `hash_mismatch` when current bytes differ from the snapshot hash, and `confirmed_duplicate_occurrences = sum(exact cluster size - 1)`.
- Config: `media_root` (optional absolute approved root, required for near detection), `phash_threshold`, `max_candidate_pairs`, `max_rejected_pairs`, `max_near_groups`, `max_frames`, `max_clusters`, `max_member_ids`, `max_evidence_ids`.
- Output: bounded `coverage` (including `by_kind`), `clusters` (exact/template, each with `member_ids_truncated`), `candidates` (near/template/uncertain), bounded `rejected` edges with reasons/distances, and per-stage `evidence_ids`; truncation counters and diagnostics are explicit. Near/template/uncertain candidates are not auto-merged into exact clusters.

## CL-04 deterministic implementation (text, links and forwards)

`text.links.duplicates` v1 scans top-level messages and nested forward children:

- Text: NFKC plus collapsed whitespace, preserving case, numbers, negation and punctuation. Normalized exact equals form `exact_duplicate` clusters. Blank and placeholder-only messages are excluded.
- Short phrases: normalized text at or below `short_text_max_chars` (default 12) is emitted in `short_phrase_clusters`; `short_phrase_duplicate_occurrences` is reported separately from informational `confirmed_duplicate_occurrences`.
- Links: grouped only by canonical http(s) URL. Scheme/host are lowercased, default ports and known tracking parameters (`utm_*`, `fbclid`, `gclid`, `mc_cid`, etc.) are removed; path, meaningful query order/values and fragment are preserved. Titles are never a key; `title_variant_count` is reported without raw titles. Missing URLs, unsupported schemes, userinfo, invalid/oversized URLs and missing hosts are excluded and counted.
- Forwards: top-level and nested forward text/link children are scanned; evidence IDs are child IDs where applicable. Link text is not double-counted as text.
- Privacy/output: raw text and titles are never emitted; text clusters expose only length/short-form and opaque cluster IDs. Canonical link URLs are emitted locally for report drill-down. Evidence IDs and all outputs are bounded by `max_clusters`, `max_member_ids` and `max_evidence_ids`.
- No semantic near matching or model calls are part of CL-04; deterministic exact grouping only. Link-title-only records are excluded rather than guessed.

## CL-07 local embedding retrieval

`text.embedding.retrieval` v1 adds bounded semantic candidates without network calls:

- Provider: `HashingEmbeddingProvider` (NFKC + casefold, word and character 2–3-gram features, signed feature hashing, top-64 features, L2 normalization). Deterministic across runs and platforms; no model download, raw-text logging or external service. `EmbeddingProvider` is the seam for a future opt-in remote provider; CL-07 ships only the local baseline.
- Eligibility: top-level and forward-child text messages. Blank, placeholder-only and shorter-than-`min_text_chars` (default 13) text is excluded and counted; link messages stay with CL-04.
- Exact bypass: identical normalized text is grouped and excluded from retrieval (`exact_pairs_excluded`); `text.links.duplicates` owns exact duplicates. Exact groups are never embedded for pairwise comparison.
- Retrieval: sparse postings over normalized vectors, top-K per message (`top_k` default 5), same `time_window_days` (default 30; 0 disables), `min_similarity` default 0.25. Each unordered pair is emitted once with its best directional rank and maximum similarity. Output is candidates only: no decision, no cluster merge, no transitive grouping.
- Bounds: `max_items` (1000), `max_comparisons` (2,000,000 posting visits), `max_postings_per_dimension` (128; common stopword-like dimensions are skipped), `max_candidates` (5000), `max_evidence_ids` (5000), `max_text_chars` (2000). Truncation is counted in `coverage` and `diagnostics`; it is never silent.
- Privacy/output: no raw text, titles or vectors are emitted. Candidates contain evidence IDs, similarity (an uncalibrated candidate score), rank and time distance; embeddings stay in memory.
- Evaluation: `analytics.evaluation.evaluate_retrieval` measures symmetric candidate Recall@K and labeled precision against frozen labeled pairs, with `None` for undefined denominators. Distant repeats are measured by running with a wider `time_window_days`; the default window may exclude them by design.

## CL-09 semantic decision and clustering

`analytics.clustering.semantic` composes CL-07 retrieval output with CL-08 decisions:

- Input: an immutable snapshot plus bounded retrieval candidates. The caller supplies an opted-in `DecisionProvider`, an optional `DecisionPolicy` and `SemanticClusteringConfig`. The engine is a typed module, not a service analyzer yet; CL-11/CL-12 own GUI/report wiring.
- Questions: the four required atomic Nouls (same event, equivalent claims, new material claim, contradiction) plus optional same-meme-template when the provider declares support.
- Edges: accepted `semantic_duplicate` edges form clusters. `same_event_with_update` is rejected as `update_veto`, `contradictory` as `conflict_veto`, `same_meme_template` as `template_relation`, and `unrelated` as `unrelated`. Provider/policy failures are `uncertain`; unknown or blank evidence is rejected before any provider call.
- Clusters: a member joins only through the cluster representative. An accepted edge to a non-representative member is `deferred` (`representative_required`); an accepted edge joining two existing clusters is `bridge_rejected` (`cross_cluster_bridge`). No transitive union by connected components. Conflict/update inside an existing cluster marks `review_required`.
- Metrics: `confirmed_duplicate_occurrences = sum(cluster size - 1)` for review-free disjoint clusters only; review-required occurrences are reported separately. Edges, rejected/uncertain/deferred candidates and truncation counters are retained.
- Bounds and privacy: `max_decisions` (200 provider calls), `max_clusters` (1000), `max_member_ids` (1000), `max_evidence_ids` (5000), `max_edges` (1000). Output contains evidence IDs, relation, uncalibrated probabilities, provider/model, timestamps and cluster metadata only; no raw message text. Decisions are optional: deterministic-only analysis remains usable without a provider.
- Tests cover update/conflict vetoes, A~B~C bridge non-merge, cross-cluster bridges, star clusters, provider failure uncertainty, bounds, determinism and cancellation.

## Whole-bundle `chatrecord` deduplication and per-sender repeat attribution (v2)

- `media.duplicates` (`version = "2"`), `text.links.duplicates` (`version = "2"`), and `SemanticDecisionAnalyzer` (`version = "2"`):
  - Merged forward bundles (`chatrecord`) that are non-empty and non-truncated are canonicalized by ordered normalized child digest via `_forward_bundle_signature` and grouped under `by_kind["forward"]` / `duplicate_clusters["forwards"]` (`content_kind: "forward"`).
  - Child expansion is suppressed on duplicate forward occurrences (`skip_children_for`) so repeating one multi-item merged forward bundle counts once as a bundle duplicate instead of inflating child text/link duplicates.
  - Per-sender confirmed repeat counts (`repeat_senders`) attribute repeats to `top_sender` (the group forwarder rather than the original quoted speaker inside `chatrecord`); `short_phrase_repeat_senders` remains tracked separately. `same_meme_template` clusters and review-required semantic clusters are excluded from `repeat_senders`.
  - Bumping analyzer versions to `"2"` automatically invalidates older v1 deterministic stage caches.
