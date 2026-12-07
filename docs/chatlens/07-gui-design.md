# GUI and report

Reuse current React/TypeScript + pywebview frontend, design consistent with Moect theme and layout. Add group context action or analytics page; Phase 0 identify exact bridge and component seams. No second GUI or HTTP server.

Flow: select existing group → date range → coverage preview (messages/media, missing types) → analyzers toggles (basic, Jev, objective/roast, topics/activity) → model configuration + consent preview (destination, data categories, estimated limit) → start → progress by stage, processed/total, failures, cancel → report. Do not block UI thread, no fake progress. Read-only analysis.

Report sections: coverage; overall and per-type repetition with denominator; high-frequency memes with thumbnail, counts and timestamps; duplicate forwarding clusters and same-event updates; activity time distribution; topics; objective and roast tabs; evidence drill-down to original local records, uncertainty/partial coverage. Clearly show unavailable data and provider failures. HTML/JSON export with explicit redaction preview, no external assets or active untrusted markup; escape text/URLs. Default exclude identifiable member data and raw images from shareable export. Keep reports local; delete run data from analytics storage without touching WeChat/Moect exports.

Acceptance: Windows desktop demo without terminal, authorized real group with one-click analysis after connection; offline fallback, cancellation, missing media and failed model request tested. Preserve upstream screens and export behavior.

## CL-11 workflow facade

`analytics/service.py` is the bridge-ready Python seam for the GUI. It adds no HTTP server, no second GUI and no detector logic.

- `WorkflowService`: `list_groups`, `preview(group_id, time_range, options)`, `start(preview_id, options)`, `status(run_id)`, `cancel(run_id)`, `list_runs(limit)`. Analysis runs on the existing `AnalysisService` bounded worker; the UI only polls progress.
- Previews cache at most two snapshot handles for 300 seconds by default. A preview is single-use once a run starts; missing/expired previews raise `WorkflowPreviewExpired`. Snapshots stay in memory and are cleared on `close`.
- `CoverageQuality` reports top-level/forward counts, kind counts, media totals by status, readable/eligible ratio, observed date spans and flags (`missing_media`, `unsupported_media`, `failed_media`, `not_requested_media`, `snapshot_diagnostics`). Status is `good`, `partial` or `empty`; missing media is never inferred away.
- `ConsentPreview` is explicit: local destination, data categories, whether network is required, provider summary, requested/available AI stages, estimated calls/tokens and warnings. Local analysis still requires `consent=True`; missing consent raises `WorkflowConsentRequired`.
- AI stages (`jev`, `objective_roast`, `topics`) are declared unavailable in this build. Previews warn when requested, and `start` raises `WorkflowUnavailable` instead of pretending to run them. CL-12 wires report/provider synthesis.
- `WorkflowOptions.include_forward_children` is passed into the activity analyzer; time ranges are parsed from ISO strings as timezone-aware half-open `[start, end)`.
- `RunView` exposes weighted stage progress, current stage, stage statuses/diagnostics, terminal state and `can_cancel`; cancellation is cooperative through `AnalysisService`. No fake percentage is generated.
- `WorkflowActions` is the host-independent dispatcher for `chatlens_groups`, `chatlens_preview`/`chatlens_coverage`, `chatlens_start`, `chatlens_status`, `chatlens_cancel` and `chatlens_runs`, returning JSON-safe mappings. The desktop bridge registers `chatlens_*` lazily in `core/service.py` through `analytics/bridge.py`, and `frontend/src/AnalyticsPage.tsx` provides group/range selection, week/month periods, coverage and consent preview, progress/cancel, report, evidence drill-down, exact quote selection and redaction-preview export; Settings provides explicit retention controls with an optional scheduled purge interval. The native Windows demo remains pending.
- Tests cover group sorting, coverage quality, consent, unavailable AI stages, background start/wait, preview cache/expiry, cancellation, dispatcher payloads, snapshot mismatch, unknown runs and configuration validation.

## CL-12 report composition, export and AI stage wiring

- `analytics/reporting/report.py` adds `ReportComposer`, `AnalysisReport`, `TypeRepetitionMetric`, `SectionStatus`, `EvidenceRecord`, and `lookup_evidence`.
  - Computes per-type denominators (`media`, `text`, `link`, `semantic`) with `None` for zero denominators and an overall top-level eligible/analyzed union rate without double-counting multi-flag messages.
  - Keeps `short_phrase_duplicate_occurrences`, `same_meme_template`, `near_duplicate` candidates, `same_event_with_update`, `contradictory`, `uncertain`, and `review_required` clusters separate from confirmed duplicate counts.
  - Provides bounded read-only `lookup_evidence` across top-level messages and nested forward children with surrounding context and optional redaction.
- `analytics/reporting/export.py` adds `ExportOptions`, `RedactionPreview`, `sanitize_report_for_export`, `preview_export`, `export_report_json`, `export_report_html`, and `write_report_export`.
  - Default export redacts text/narratives, masks member pseudonyms (`member_#N`), strips raw image paths, masks canonical link URLs, and includes the `pseudonymization_is_not_anonymization_review_before_sharing` warning.
  - HTML export uses strict `Content-Security-Policy` (`default-src 'none'; style-src 'unsafe-inline'; img-src 'none';`), escapes all dynamic fields (`html.escape(..., quote=True)`), and contains no scripts or external assets.
- `analytics/analyzers/ai_stages.py` wraps `SemanticDecisionAnalyzer`, `SummaryAnalyzer`, and `TopicAnalyzer` on top of `AnalysisService.submit(..., extra_analyzers=...)` and `AnalysisContext.stage_outputs`.
- `WorkflowService` and `WorkflowActions` now expose `report`, `evidence`, `preview_export`, `export_report`, and `delete_run` (actions: `chatlens_report`, `chatlens_evidence`, `chatlens_export_preview`, `chatlens_export_report`, `chatlens_delete_run`), auto-forward `media_root` from `JsonlExportAdapter.approved_root` and `utc_offset_minutes`, and enable AI stages when configured providers are enabled (while preserving `WorkflowUnavailable` when unconfigured).

## CL-18 on-demand historical period reports

- `analytics/periods.py` adds `PeriodKind.week`/`month`, `week_period`, `month_period`, `period_for`, `previous_period`, `next_period`, and bounded `list_periods`.
- Periods use local wall-clock boundaries: weeks run Monday 00:00 to next Monday 00:00; months run first day 00:00 to the first day of the next month. `ReportPeriod.time_range()` exposes the half-open UTC range used by analyzers.
- Each period carries a stable `key` (kind, local dates, timezone and explicit offset marker), a display `label` (`2026-W01` / `2026-01`), and local plus UTC ISO timestamps in `to_dict()`.
- `WorkflowService.preview_period(group_id, period, options)` calls the normal preview/consent/snapshot path with the period's exact range and returns `PeriodPreview`. Starting and reporting still use the existing `start`/`report` flow; there is no scheduler, watcher, background monitoring or automatic delivery.
- Bridge actions `chatlens_periods` (kind/start/end/timezone/offset/limit) and `chatlens_period_preview` (group/kind/anchor/timezone/offset/options) list or select periods. `list_periods` raises on a range exceeding its limit instead of silently truncating.
- Hosts without IANA tzdata (some Windows deployments) must pass `utc_offset_minutes`; otherwise the period API fails closed with `PeriodError`. The GUI period picker passes the local offset and remains explicit; calendar controls and scheduled delivery remain pending.
- Tests cover ISO week/month boundaries, year rollover, previous/next contiguity, bounded listing, exact preview/run ranges, dispatcher payloads and explicit consent-to-start.

## Desktop AI provider wiring, repeater/banter/poster UX & Moect UI alignment

- Settings adds `ProviderSettings` (`frontend/src/ProviderSettings.tsx`) via `chatlens_providers_status` / `chatlens_providers_set` / `chatlens_providers_models` / `chatlens_providers_test` to configure optional `generation` (LLM) and `decision` (Jev) endpoints independently, pick suggested or live-discovered `/models`, pass `x-opencode-session` (`session_id`) automatically/optionally for `opencode-*`, and run synthetic connectivity probes before saving.
- `AnalyticsPage` adds optional AI stage toggles (`jev`, `objective_roast`, `topics`) gated by `available_ai_stages`, honest coverage/consent destination and call/token previews, **群聊总结与多风格打趣** (objective tab + 4-style group/target banter switcher backed by `chatlens_banter_generate`), **高频复读 / 火星群友榜** (`repeaters` + "选 TA 打趣"), **热门话题**, **高频梗图与模板变体**, **Jev 语义事件更新与矛盾**, and `forwards` (`合并转发记录`) clusters.
- `ExportReportDialog` defaults to `png` (`PNG 总结海报长图`, rendered locally at `1080px` width by `analytics/reporting/poster.py` using `core.themes.palette` and HarmonyOS Sans SC fonts, following desktop theme/accent and selected banter card) alongside `html` and `json`, with explicit `redact` and `include_member_pseudonyms` controls.
- Desktop ChatLens controls align with the custom Moect fork UI (`PillDropdown frosted`, `SelectionCheckbox`, `Switch`, `DialogContent frosted`, `.accent-choice`, and `ui/glass.css` / `globals.css` semantic tokens).
