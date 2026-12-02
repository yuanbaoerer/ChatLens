# Evaluation and release gates

Synthetic fixtures plus authorized local labeled Chinese examples (target >=300 pairs, split by event/template into calibration and holdout; no real samples in Git). Include exact repeats, compressed/cropped image, GIF variants, changed captions, short banter, paraphrases, forwarded articles, event updates, negations, conflicting numbers, irrelevant near-topic and uncertain examples. Track candidate recall separately from judge quality and end-to-end cluster quality.

Compare A deterministic baseline; B embedding only; C embedding+Jev; D embedding+LLM judge on same frozen candidate pairs and holdout; also full pipeline retrieval. Report precision/recall/F1, confusion matrix, Recall@K, false merge rate for updates/contradictions, cluster purity, cost per 1k messages, call count, P50/P95 latency and repeated-run consistency. Suggested targets (not verified): exact fixtures 100%; semantic precision >=95%, recall >=85%, update false merge <=5%, Recall@K >=95%. Report denominators, confidence/limitations and sample size; missed targets block automated confident merge or require explicit review, not fake success.

LLM: evidence IDs valid, quotes exact, stats match computed data, topic coverage against human annotations, injection/adversarial inputs, humor grounded and non-abusive. Automated schema and citation checks + manual sample review. Regression: existing Moect build/export/demo, analytics unit/integration and synthetic desktop workflow; actual Windows run required for release, disclose skipped tests. Release acceptance includes no sensitive files/logging, provider opt-in, cancellation/partial report, and GPL compliance.

## CL-07 candidate recall tooling

`analytics.evaluation.evaluate_retrieval(candidates, labeled_pairs, k=...)` measures symmetric candidate Recall@K and labeled precision on frozen pairs, reports denominators and returns `None` for undefined rates. Candidate recall stays separate from Jev/LLM judge quality. To measure distant repeats, run retrieval with a wider `time_window_days` and report the window explicitly; the default window is a bounded product setting, not an evaluation constant.

## CL-13 labeled pairs and four baselines

`analytics.evaluation` consumes a strict local dataset and runs four adjudicators over the same frozen pairs:

- A `DeterministicPairBaseline`: CL-04-style NFKC plus collapsed-whitespace exact text equality, zero provider calls.
- B `EmbeddingPairBaseline`: CL-07 local hashing embeddings and one explicit cosine threshold.
- C `DecisionPairBaseline`: CL-08 atomic questions composed by `DecisionPolicy`; update/contradiction vetoes stay distinct and provider failures become `uncertain`.
- D `LLMJudgePairBaseline`: versioned `cl-13-pair-judge-v1` prompt, redacted bounded snippets, strict JSON schema, and a confidence floor. Chat text remains untrusted quoted data.

The dataset format is JSON with `pair_id`, evidence IDs, both texts/timestamps, one gold label (`duplicate`, `same_event_update`, `contradiction`, `same_meme_template`, `unrelated`, `uncertain`), `split` (`calibration`/`holdout`), an event/template `group_id`, and an optional frozen `retrieved_rank`. The loader rejects unknown keys, duplicate evidence pairs and any `group_id` leaking across calibration and holdout. Synthetic fixtures stay in Git; authorized holdouts must stay local and out of reports.

`run_evaluation(dataset, baselines, split=..., k=5, repeats=1, pricing=None)` reports per baseline:

- TP/FP/TN/FN, precision/recall/F1 and a label-by-prediction confusion matrix.
- General false-merge rate plus separate update and contradiction merge rates.
- Gold uncertain pairs outside precision/recall, with unsafe merges counted separately.
- Recall@K and candidate precision from frozen ranks.
- Connected-component cluster purity/coverage over gold and predicted duplicate edges.
- Provider calls, token usage, optional caller-supplied USD pricing per 1k messages, P50/P95 latency, and repeated-run consistency when `repeats > 1`.

Provider exceptions become visible `uncertain` predictions with an error count; cancellation still propagates. Report JSON contains only aggregates and configuration, never message text, evidence IDs, senders or provider payloads.

### Synthetic baseline result (not release evidence)

The repository fixture `tests/analytics/data/evaluation_pairs.json` has 22 entirely synthetic Chinese pairs split 10 calibration / 12 holdout by event/template group. Holdout contains 3 duplicates, 3 contradictions, 2 same-meme-template, 2 unrelated, 1 update and 1 uncertain pair. The numbers below come from the actual deterministic and local-embedding implementations on WSL; they are plumbing/quality sanity for the fixture, not Chinese production accuracy.

| Baseline | Precision | Recall | F1 | False merges | Update merge rate | Contradiction merge rate | Cluster purity / coverage |
|---|---:|---:|---:|---:|---:|---:|---:|
| A deterministic | 1.0 | 0.333 | 0.5 | 0 | 0.0 | 0.0 | 1.0 / 0.333 |
| B embedding, threshold 0.75 | 1.0 | 0.667 | 0.8 | 0 | 0.0 | 0.0 | 1.0 / 0.667 |

Frozen candidate retrieval at K=5: Recall@5 = 1.0, candidate precision@5 = 0.333, 12 candidates for 3 labeled duplicate pairs. B made 23 local embedding calls (one per unique normalized text after caching) and A made none. The 0.75 threshold is fixed and uncalibrated; on the calibration split B merges one update at score 0.795, so threshold selection requires an authorized holdout.

C and D are exercised in WSL only with mock providers. Their aggregation, failure handling, redaction and schema checks are tested, but **no model-quality metrics are published** because CI has no labeled authorized holdout or live endpoint. The >=300-pair target, manual LLM sample review, real provider cost/latency and Windows runs remain pending and block a release-quality claim.
