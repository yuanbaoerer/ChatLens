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
- `WorkflowActions` is the host-independent dispatcher for `chatlens_groups`, `chatlens_preview`/`chatlens_coverage`, `chatlens_start`, `chatlens_status`, `chatlens_cancel` and `chatlens_runs`, returning JSON-safe mappings. Registering it in `core/service.py` and adding the React analytics page remain pending because `core/` and `frontend/` are protected upstream areas in this repository; the Windows desktop demo is a separate acceptance item.
- Tests cover group sorting, coverage quality, consent, unavailable AI stages, background start/wait, preview cache/expiry, cancellation, dispatcher payloads, snapshot mismatch, unknown runs and configuration validation.
