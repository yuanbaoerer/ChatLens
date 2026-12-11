export type ChatlensRunStatus='queued'|'running'|'succeeded'|'partial'|'failed'|'cancelled'|'interrupted'
export type ChatlensStageStatus='pending'|'running'|'succeeded'|'failed'|'skipped'|'cancelled'|'interrupted'

export interface ChatlensGroup{
  source_id:string
  account_scope:string
  group_id:string
  display_name:string
  message_count_hint:number|null
  last_active_at?:number|null
}

export interface ChatlensGroupMember{
  sender_pseudonym:string
  display_name:string
  message_count:number
  last_active_at:number|null
}

export interface ChatlensMediaTotals{
  eligible:number
  readable:number
  missing:number
  unsupported:number
  failed:number
  not_requested:number
}

export interface ChatlensCoverage{
  status:'good'|'partial'|'empty'
  total_top_level:number
  forward_child_count:number
  timezone:string
  earliest_at:string|null
  latest_at:string|null
  by_kind:Record<string,number>
  media_by_kind:Record<string,Partial<ChatlensMediaTotals>>
  media_totals:Partial<ChatlensMediaTotals>
  media_coverage_ratio:number|null
  flags:string[]
  snapshot_diagnostics:string[]
}

export interface ChatlensConsent{
  required:boolean
  destination:string
  network_required:boolean
  data_categories:string[]
  providers:string[]
  requested_ai_stages:string[]
  available_ai_stages:string[]
  estimated_calls:number
  estimated_input_tokens:number
  warnings:string[]
}

export interface ChatlensPreview{
  preview_id:string
  group:ChatlensGroup
  time_range:{start:string|null;end:string|null}
  snapshot_id:string
  coverage:ChatlensCoverage
  consent:ChatlensConsent
  created_at:string
  expires_at:string
}

export interface ChatlensStage{
  index:number
  analyzer_id:string
  version:string
  status:ChatlensStageStatus
  progress:number
  progress_message:string|null
  error_type:string|null
  diagnostics:string[]
}

export interface ChatlensRun{
  run_id:string
  snapshot_id:string
  group_id:string
  status:ChatlensRunStatus
  progress:number
  current_stage:string|null
  can_cancel:boolean
  stages:ChatlensStage[]
  coverage:Record<string,unknown>
  diagnostics:string[]
  created_at:string|null
  started_at:string|null
  finished_at:string|null
}

export interface ChatlensRepetitionOverall{
  eligible_messages:number|null
  analyzed_messages:number|null
  coverage_ratio:number|null
  confirmed_duplicate_messages:number|null
  duplicate_rate:number|null
  denominator_note:string
}

export interface ChatlensTypeMetric{
  kind:string
  eligible:number
  analyzed:number
  unresolved:number
  coverage_ratio:number|null
  confirmed_duplicate_occurrences:number
  duplicate_rate:number|null
  clusters:number
}

export interface ChatlensRepetition{
  overall:ChatlensRepetitionOverall
  by_type:Record<string,ChatlensTypeMetric>
  separate_counts:Record<string,number>
}

export interface ChatlensActivity{
  active_days:number
  busiest_date:{date:string;count:number}|null
  busiest_hour:{hour:number;count:number}|null
  busiest_weekday:{weekday:number;count:number}|null
  top_level_messages:number
  messages_analyzed:number
  media_messages:number
  link_messages:number
  reply_messages:number
  forward_messages:number
  forward_child_messages:number
  first_message_at:string|null
  last_message_at:string|null
  timezone:string
  top_senders:{sender:string;count:number}[]
  hour_distribution?:number[]
  weekday_distribution?:number[]
}

export interface ChatlensActivityEnvelope{
  activity:ChatlensActivity
  coverage?:Record<string,unknown>
}

export type ChatlensActivityPayload=ChatlensActivityEnvelope|ChatlensActivity|null

export interface ChatlensSection{
  name:string
  status:'available'|'partial'|'unavailable'|'disabled'|'failed'
  reason:string|null
  error_type:string|null
  diagnostics:string[]
}

export interface ChatlensQuote{
  evidence_id:string
  text:string
  sender_pseudonym:string
  sent_at:string
  kind:string
  truncated:boolean
}

export interface ChatlensPeriod{
  kind:'week'|'month'
  start:string
  end:string
  time_range:{start:string;end:string}
  timezone:string
  utc_offset_minutes:number|null
  label:string
  key:string
}

export interface ChatlensPeriodPreview{
  period:ChatlensPeriod
  preview:ChatlensPreview
}

export interface ChatlensMeme{
  cluster_id:string
  relation:string
  media_kinds:string[]
  reuse_frequency:number
  duplicate_occurrences:number
  unique_sender_count:number
  first_seen:string|null
  last_seen:string|null
  representative_evidence_id:string
  member_evidence_ids:string[]
  member_ids_truncated:boolean
  caption_variant_count:number
  thumbnail_relative_path:string|null
}

export interface ChatlensTopicItem{
  label:string
  count?:number
  evidence_ids:string[]
}

export interface ChatlensTopics{
  topics:ChatlensTopicItem[]
  model_ids?:string[]
  diagnostics?:string[]
}

export interface ChatlensNarrativeClaim{
  text:string
  evidence_ids:string[]
  fact_ids:string[]
}

export interface ChatlensNarrative{
  objective:string
  roast:string
  topics:{label:string;evidence_ids:string[]}[]
  claims:ChatlensNarrativeClaim[]
  quotes:ChatlensQuote[]
  evidence_ids:string[]
  model_ids?:string[]
  diagnostics?:string[]
}

export interface ChatlensRepeater{
  rank:number
  sender_pseudonym:string
  repeat_count:number
  total_messages:number|null
  by_kind:{
    media:number
    forward:number
    link:number
    text:number
    semantic:number
  }
  short_phrase_repeats:number
  sample_evidence_ids:string[]
}

export interface ChatlensBanterStyle{
  id:string
  label:string
}

export interface ChatlensBanterEntry{
  key:string
  style:string
  style_label:string
  target_type:'group'|'member'
  target_sender:string|null
  text:string
  model_id?:string|null
  prompt_version?:string|null
  prompt_hash?:string|null
  source?:string
}

export interface ChatlensBanterState{
  styles:ChatlensBanterStyle[]
  active_key:string|null
  entries:Record<string,ChatlensBanterEntry>
}

export interface ChatlensProviderSectionStatus{
  enabled:boolean
  profile:string
  endpoint:string|null
  endpoint_host:string|null
  model:string
  api_key_env:string
  timeout_seconds:number
  session_id?:string|null
  has_saved_key:boolean
  has_session_key:boolean
  has_env_key:boolean
  key_source:'saved'|'session'|'env'|'none'
  key_persistence?:string
  ready:boolean
  requires_api_key?:boolean
  issues?:string[]
  default_model?:string
  suggested_models?:string[]
  error:string|null
  json_mode?:boolean
  extra_headers?:Record<string,string>
  max_calls?:number
  max_input_tokens?:number
  max_output_tokens?:number
}

export type ChatlensProviderSection=ChatlensProviderSectionStatus

export interface ChatlensProviderPreset{
  id:string
  label:string
  endpoint:string|null
  default_model:string
  suggested_models?:string[]
  api_key_env:string
  requires_endpoint:boolean
  requires_api_key?:boolean
}

export interface ChatlensProviderModelsResult{
  models:string[]
  endpoint_host:string
  models_url:string
  total_catalog_count?:number
  compatible_count?:number
  filtered_out_count?:number
  filter_fallback?:boolean
  models_truncated?:boolean
}

export interface ChatlensProviderTestResult{
  ok:boolean
  kind:string
  endpoint_host:string
  model_id:string
  latency_ms:number
  used_session_header:boolean
}

export interface ChatlensProvidersStatus{
  persistence_mode:'dpapi'|'session_only'
  generation:ChatlensProviderSectionStatus
  decision:ChatlensProviderSectionStatus
  embedding?:ChatlensProviderSectionStatus
  available_ai_stages:string[]
  presets:{
    generation:ChatlensProviderPreset[]
    decision:ChatlensProviderPreset[]
    embedding?:ChatlensProviderPreset[]
  }
}

export interface ChatlensMemberFocusSummary{
  selected_member_count:number
  selected_top_level_messages:number
  selected_eligible_messages:number
  selected_analyzed_messages:number
  group_repeat_messages:number
  group_duplicate_rate:number|null
  repeated_others_messages:number
  repeated_within_selected_messages:number
  internal_duplicate_messages:number
  internal_duplicate_rate:number|null
  shared_clusters:number
  cross_member_shared_clusters:number
  short_phrase_repeats:number
  by_kind:Record<string,number>
  pairwise_skipped:boolean
  pairwise_truncated:boolean
  clusters_truncated:boolean
}

export interface ChatlensMemberFocusItem{
  sender_pseudonym:string
  total_messages:number
  eligible_messages:number
  analyzed_messages:number
  group_repeat_count:number
  group_duplicate_rate:number|null
  self_repeat_count:number
  with_selected_repeat_count:number
  against_others_repeat_count:number
  by_kind:Record<string,number>
  short_phrase_repeats:number
  sample_evidence_ids:string[]
}

export interface ChatlensMemberPairOverlap{
  left_sender:string
  right_sender:string
  shared_clusters:number
  shared_occurrences:number
  by_kind:Record<string,number>
  sample_evidence_ids:string[]
}

export interface ChatlensMemberFocusCluster{
  cluster_id:string
  kind:string
  relation:string
  scope:'within_selected'|'against_group'
  occurrence_count:number
  selected_occurrence_count:number
  selected_repeat_count:number
  selected_senders:string[]
  unique_sender_count:number
  extra_label:string|null
  first_seen:string|null
  last_seen:string|null
  sample_evidence_ids:string[]
}

export interface ChatlensMemberFocus{
  mode:'group_context'
  selected_senders:string[]
  summary:ChatlensMemberFocusSummary
  members:ChatlensMemberFocusItem[]
  pairwise_overlap:ChatlensMemberPairOverlap[]
  clusters:ChatlensMemberFocusCluster[]
}

export interface ChatlensReport{
  report_version:string
  run_id:string
  snapshot_id:string
  group_id:string
  group_name:string|null
  time_range:{start:string|null;end:string|null}
  timezone:string
  generated_at:string
  run_status:ChatlensRunStatus
  coverage:ChatlensCoverage
  repetition:ChatlensRepetition
  memes:ChatlensMeme[]
  media_near_candidates:Record<string,unknown>[]
  duplicate_clusters:Record<string,Record<string,unknown>[]>
  semantic_updates:Record<string,unknown>[]
  semantic_conflicts:Record<string,unknown>[]
  uncertain_items:Record<string,Record<string,unknown>[]>
  activity:ChatlensActivityPayload
  topics:ChatlensTopics|null
  narrative:ChatlensNarrative|null
  sections:Record<string,ChatlensSection>
  diagnostics:string[]
  limitations:string[]
  selected_quotes:ChatlensQuote[]
  repeaters:ChatlensRepeater[]
  banter:ChatlensBanterState|null
  member_focus?:ChatlensMemberFocus|null
}

export interface ChatlensEvidenceContext{
  evidence_id:string
  sent_at:string|null
  sender_pseudonym:string|null
  kind:string
  text:string|null
}

export interface ChatlensEvidenceRecord{
  evidence_id:string
  found:boolean
  record_type:string|null
  parent_message_id:string|null
  sent_at:string|null
  sender_pseudonym:string|null
  kind:string
  text:string|null
  media_refs:Record<string,unknown>[]
  link_meta:Record<string,unknown>|null
  reply_to:Record<string,unknown>|null
  local_locator:Record<string,unknown>|null
  context_before:ChatlensEvidenceContext[]
  context_after:ChatlensEvidenceContext[]
  redacted:boolean
}

export interface ChatlensExportPreview{
  format:string
  destination:string
  redact:boolean
  included_sections:string[]
  excluded_data:string[]
  warnings:string[]
  estimated_bytes:number
  preview_data_url?:string|null
}

export interface ChatlensExportResult{
  run_id:string
  format:string
  redaction_preview:ChatlensExportPreview
  path:string
  filename:string
  bytes:number
}

export interface ChatlensRetentionPolicy{
  max_age_days:number|null
  max_runs:number|null
}

export interface ChatlensRetentionStatus{
  policy:ChatlensRetentionPolicy|null
  schedule_hours:number|null
  last_purge_at:string|null
  next_purge_at:string|null
  runs:number
  active_runs:number
}

export interface ChatlensRetentionPurge{
  deleted:number
  deleted_run_ids:string[]
  kept:number
  skipped_active:number
  skipped_invalid:number
  failed:number
}

export interface ChatlensMediaPreview{
  run_id:string
  evidence_id:string
  available:boolean
  data_url:string|null
  mime:string|null
  width:number|null
  height:number|null
  reason:string|null
}

export interface ChatlensCacheStats{
  entries:number
  hits:number
  total_bytes:number
  cleared_entries?:number
}
