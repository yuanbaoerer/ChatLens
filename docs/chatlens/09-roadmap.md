# Roadmap (proposed)

Each task uses focused PR, tests, evidence, no auto-merge. Dependencies are logical task IDs, not assumed GitHub issue numbers.

## Implementation status

| ID | Repository status | Verification |
|---|---|---|
| CL-00 | Audit and hybrid development guide merged in [PR #2](https://github.com/yuanbaoerer/ChatLens/pull/2) (`720af50`). | WSL audit and synthetic read checks completed. Windows native build, WebView2 demo, WeChat integration and authorized media coverage remain pending. See the [Windows acceptance checklist](phase0-audit.md#72-无法在-wsl-完成的验证status-blocked--需在-windows-原生环境执行). |
| CL-01 | Adapter and immutable snapshot merged in [PR #3](https://github.com/yuanbaoerer/ChatLens/pull/3) (`a3fd26e`). | 19 Analytics tests and 8 Moect baseline tests passed in WSL with Python 3.11 before merge. Import of an authorized Windows export remains pending. |
| CL-02 | Analyzer/service/run lifecycle merged in [PR #4](https://github.com/yuanbaoerer/ChatLens/pull/4) (`7185173`). | 47 Analytics tests and 8 Moect baseline tests passed in WSL with Python 3.11 before merge. Windows native workspace-lock, WebView2 demo and WeChat integration checks remain pending. |
| CL-03 | Image/GIF/sticker detection merged in [PR #5](https://github.com/yuanbaoerer/ChatLens/pull/5) (`8a676a5`). | 76 Analytics tests and 8 Moect baseline tests passed in WSL with Python 3.11 before merge. Windows native workspace-lock, WebView2 demo and WeChat integration checks remain pending. |
| CL-04 | Text/link/forward detection merged in [PR #6](https://github.com/yuanbaoerer/ChatLens/pull/6) (`8a1ef62`). | 93 Analytics tests and 8 Moect baseline tests passed in WSL with Python 3.11 before merge. Windows native workspace-lock, WebView2 demo and WeChat integration checks remain pending. |
| CL-05 | Generation provider merged in [PR #7](https://github.com/yuanbaoerer/ChatLens/pull/7) (`2167242`). | 116 Analytics tests and 8 Moect baseline tests passed in WSL with Python 3.11 before merge. Windows native workspace-lock, WebView2 demo and WeChat integration checks remain pending. |
| CL-06 | Objective/roast summary merged in [PR #8](https://github.com/yuanbaoerer/ChatLens/pull/8) (`1bb11df`). | 149 Analytics tests (including 33 CL-06 summary tests) and 8 Moect baseline tests passed in WSL with Python 3.11 before merge. Windows native workspace-lock, WebView2 demo and WeChat integration checks remain pending. |
| CL-07 | Local embedding retrieval merged in [PR #10](https://github.com/yuanbaoerer/ChatLens/pull/10) (`8688ebf`). | 170 Analytics tests (including 21 CL-07 provider/retrieval/evaluation tests) and 8 Moect baseline tests passed in WSL with Python 3.11 before merge. Windows native workspace-lock, WebView2 demo and WeChat integration checks remain pending. |
| CL-08 | Jev decision provider merged in [PR #12](https://github.com/yuanbaoerer/ChatLens/pull/12) (`115fbde`). | 197 Analytics tests (including 27 CL-08 decision provider/policy tests) and 8 Moect baseline tests passed in WSL with Python 3.11 before merge. Official TypeSafe contract verified from documentation; a live authorized endpoint call remains pending. Windows native checks remain pending. |
| CL-09 | Semantic decision and clustering merged in [PR #14](https://github.com/yuanbaoerer/ChatLens/pull/14) (`6f30f28`). | 213 Analytics tests (including 16 CL-09 clustering tests) and 8 Moect baseline tests passed in WSL with Python 3.11 before merge. Windows native checks remain pending. |
| CL-10 | Activity and topics merged in [PR #16](https://github.com/yuanbaoerer/ChatLens/pull/16) (`90b387a`). | 234 Analytics tests (including 21 CL-10 activity/topic tests) and 8 Moect baseline tests passed in WSL with Python 3.11 before merge. Windows native checks remain pending. |
| CL-11 | GUI workflow facade merged in [PR #18](https://github.com/yuanbaoerer/ChatLens/pull/18) (`261f982`). | 244 Analytics tests (including 10 CL-11 workflow tests) and 8 Moect baseline tests passed in WSL with Python 3.11 before merge. `core/service.py`/`frontend` bridge registration and the Windows desktop demo remain pending; AI stages are explicitly unavailable. |
| CL-12 | Report composition, redacted HTML/JSON export, AI stage wiring, and OpenCode Go Jev/LLM support merged into `main` (`f1d3f51`, feature commit `7bdb9b9`). | 254 Analytics tests (including 10 new CL-12/OpenCode tests) and 8 Moect baseline tests passed in WSL with Python 3.11. Live TypeSafe/OpenCode endpoint calls, `core/service.py`/`frontend` bridge registration, and Windows native checks remain pending. |
| CL-13 | Labeled pair dataset, four evaluation baselines, aggregate metrics and synthetic holdout merged in [PR #20](https://github.com/yuanbaoerer/ChatLens/pull/20) (`0d962fa`, feature commit `49cd395`). | 282 Analytics tests (including 28 CL-13 dataset/baseline/metrics/harness tests) and 8 Moect baseline tests passed in WSL with Python 3.11. Synthetic deterministic/embedding metrics are recorded in [08-evaluation.md](08-evaluation.md#synthetic-baseline-result-not-release-evidence); authorized holdout and live Jev/LLM quality, cost/latency and Windows checks remain pending. |
| CL-14 | Privacy/security hardening merged in [PR #21](https://github.com/yuanbaoerer/ChatLens/pull/21) (`830285f`, feature commit `89a6701`). | 292 Analytics tests (including 10 CL-14 privacy/security tests) and 8 Moect baseline tests passed in WSL with Python 3.11. Windows ACL/DPAPI, retention purge, authorized live-provider log/payload review and Windows native checks remain pending. |
| CL-15 | Structured Windows acceptance runner and GitHub Actions workflow merged in [PR #22](https://github.com/yuanbaoerer/ChatLens/pull/22) (`4e7687c`, feature commit `e2ba941`). Automated CI pass recorded in [windows-acceptance.md](windows-acceptance.md). | 300 Analytics tests (including 8 CL-15 runner tests) and 8 Moect baseline tests pass in WSL and on the Windows `windows-latest` runner ([run 46652913486](https://github.com/yuanbaoerer/ChatLens/actions/runs/46652913486)); frontend build, source/frozen self-checks and PyInstaller package build passed. Interactive WebView2 demo, real WeChat 4.x integration, installer behavior and authorized media coverage remain manual. |
| CL-16 | Exact local source quotes and stored-summary roast regeneration merged in [PR #23](https://github.com/yuanbaoerer/ChatLens/pull/23) (`5d71bf7`, feature commit `b851866`). | 307 Analytics tests (including 7 CL-16 quote/style tests) and 8 Moect baseline tests pass in WSL and on the Windows `windows-latest` runner ([run 46823133345](https://github.com/yuanbaoerer/ChatLens/actions/runs/46823133345)); frontend build, self-checks and package build also passed. GUI quote picker, live provider calls and Windows manual WebView2/WeChat/installer checks remain pending. |
| CL-17 | Content-addressed deterministic stage cache with idempotent upsert, LRU pruning and version/config/prerequisite invalidation merged in [PR #24](https://github.com/yuanbaoerer/ChatLens/pull/24) (`337cedd`, feature commit `de60ef3`). | 318 Analytics tests (including 11 CL-17 cache tests) and 8 Moect baseline tests pass in WSL and on the Windows `windows-latest` runner ([run 46840495498](https://github.com/yuanbaoerer/ChatLens/actions/runs/46840495498)); frontend build, self-checks and package build also passed. Cache granularity is whole-stage; media/LLM/artifact stages are intentionally uncached. Windows manual checks and live-provider evaluation remain pending. |
| CL-18 | Next implementation task. | Planned scope is user-selected historical periods for periodic reports without background monitoring. |

## Task roadmap

| ID | Priority | Task | Dependency | Acceptance |
|---|---|---|---|---|
| CL-00 | P0 | Audit and reproduce Moect baseline | — | actual file/line seam map, baseline build/demo evidence, authorized media coverage; missing capabilities documented |
| CL-01 | P0 | Adapter and immutable snapshot | 00 | stable IDs, paging/time range, media status, JSONL fixture |
| CL-02 | P0 | Analyzer/service/run lifecycle | 01 | typed registry, progress/cancel, local run persistence |
| CL-03 | P0 | Image/GIF/sticker detection | 02 | exact/near fixtures, missing assets excluded, caption and GIF safeguards |
| CL-04 | P0 | Text/link/forward detection | 02 | normalization, stable grouping, conservative URL rules |
| CL-05 | P0 | Generation provider | 02 | mock + opt-in real endpoint, schema validation and budgets |
| CL-06 | P0 | Objective/roast summary | 04,05 | chunk+reduce, grounded facts, injection tests |
| CL-07 | P0 | Embedding retrieval | 04 | bounded candidates, recall measurement, local baseline |
| CL-08 | P0 | Jev provider | 02 | official API verified, mock/real test, failure uncertainty |
| CL-09 | P0 | Semantic decision and clustering | 07,08 | update/conflict veto, nontransitive cluster tests |
| CL-10 | P0 | Activity and topics | 02,05 | exact stats, evidence-backed topic labels |
| CL-11 | P0 | GUI workflow | 01,02 | select group/range, quality, progress/cancel, consent |
| CL-12 | P0 | Report composer/export | 03,04,06,09,10,11 | evidence drill-down, denominators, partial/escaped redacted export |
| CL-13 | P0 | Evaluation | 02 onward | four comparison baselines, labeled holdout, published non-sensitive metrics |
| CL-14 | P0 | Privacy/security | 01 onward | opt-in, redaction, isolation, secret/log tests; applies to all phases |
| CL-15 | P0 | Windows packaging/E2E | all P0 | original features + complete desktop workflow, source/license compliance |
| CL-16 | P1 | Quotes and report styles | 12 | exact source quotes and style regeneration |
| CL-17 | P1 | Incremental analysis/cache | 12 | idempotent refresh and versioned invalidation |
| CL-18 | P1 | Periodic reports | 12 | user-selected historical periods, no background monitoring |

Sequence: CL-00 first alone, then adapter/lifecycle; deterministic report vertical slice and GUI shell; ordinary LLM; Jev/embedding; full report and evaluation. Privacy starts with first data handling. No broad infrastructure or unsupported live monitoring. A partial deterministic product is not the full MVP; release after complete P0 with honest coverage.

## Original CL-00 task brief
Read AGENTS.md and docs/chatlens. Work only on CL-00. On Windows reproduce upstream documented Python 3.11, npm frontend build and demo/installer where feasible. Trace actual read-only service/export/media/bridge/task seams with file+line pointers and data examples (synthetic only in repo); record version, baseline commit, command outputs, missing media and build limitations. Validate authorized sample locally without uploading or publishing it; if environment lacks Windows/WeChat, document exact user-run checks and mark blocked. Propose minimal adapter and GUI integration seams and tests. Add audit report docs/chatlens/phase0-audit.md, no functional change, no credentials, no security bypass, no automatic merge. Open PR to this fork; stop after CL-00.
