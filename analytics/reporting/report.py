"""CL-12 report composition and local evidence drill-down for ChatLens."""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any

from analytics.analysis_store import RunRecord, StageRecord, StageStatus
from analytics.models import ForwardChild, MediaRef, MediaRole, Message, Snapshot
from analytics.privacy import redact_text
from analytics.prompts import BANTER_STYLES
from analytics.reporting.member_focus import compute_member_focus
from analytics.reporting.summary import extract_repeaters

REPORT_VERSION = "cl-12-v2"
_MEDIA_TOTAL_KEYS = ("eligible", "readable", "missing", "unsupported", "failed", "not_requested")
_IMAGE_KINDS = frozenset({"image", "emoji", "sticker"})


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _freeze_mapping(value: Mapping[str, Any]) -> Mapping[str, Any]:
    return MappingProxyType(dict(value))


def _plain_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _plain_json(val) for key, val in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_json(item) for item in value]
    return value


@dataclass(frozen=True)
class EvidenceRecord:
    """One local evidence record (message or forward child) with optional context."""

    evidence_id: str
    found: bool
    record_type: str | None = None
    parent_message_id: str | None = None
    sent_at: str | None = None
    sender_pseudonym: str | None = None
    kind: str | None = None
    text: str | None = None
    media_refs: tuple[Mapping[str, Any], ...] = ()
    link_meta: Mapping[str, Any] | None = None
    reply_to: Mapping[str, Any] | None = None
    local_locator: Mapping[str, Any] | None = None
    context_before: tuple[Mapping[str, Any], ...] = ()
    context_after: tuple[Mapping[str, Any], ...] = ()
    redacted: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.evidence_id, str) or not self.evidence_id:
            raise ValueError("evidence_id must be a non-empty string")
        object.__setattr__(self, "media_refs", tuple(MappingProxyType(dict(item)) for item in self.media_refs))
        if self.link_meta is not None:
            object.__setattr__(self, "link_meta", MappingProxyType(dict(self.link_meta)))
        if self.reply_to is not None:
            object.__setattr__(self, "reply_to", MappingProxyType(dict(self.reply_to)))
        if self.local_locator is not None:
            object.__setattr__(self, "local_locator", MappingProxyType(dict(self.local_locator)))
        object.__setattr__(
            self,
            "context_before",
            tuple(MappingProxyType(dict(item)) for item in self.context_before),
        )
        object.__setattr__(
            self,
            "context_after",
            tuple(MappingProxyType(dict(item)) for item in self.context_after),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "found": self.found,
            "record_type": self.record_type,
            "parent_message_id": self.parent_message_id,
            "sent_at": self.sent_at,
            "sender_pseudonym": self.sender_pseudonym,
            "kind": self.kind,
            "text": self.text,
            "media_refs": [dict(item) for item in self.media_refs],
            "link_meta": dict(self.link_meta) if self.link_meta is not None else None,
            "reply_to": dict(self.reply_to) if self.reply_to is not None else None,
            "local_locator": dict(self.local_locator) if self.local_locator is not None else None,
            "context_before": [dict(item) for item in self.context_before],
            "context_after": [dict(item) for item in self.context_after],
            "redacted": self.redacted,
        }


def _render_media_ref(ref: Any, *, redact: bool) -> dict[str, Any]:
    payload = ref.to_dict()
    if redact:
        payload["relative_path"] = None
    return payload


def _render_link_meta(link: Any, *, redact: bool, redact_terms: Sequence[str]) -> dict[str, Any] | None:
    if link is None:
        return None
    payload = link.to_dict()
    if redact:
        payload["url"] = "[链接]"
        payload["title"] = redact_text(payload.get("title", ""), max_chars=500, terms=redact_terms)
        payload["description"] = redact_text(payload.get("description", ""), max_chars=500, terms=redact_terms)
    return payload


def _render_reply(reply: Any, *, redact: bool, redact_terms: Sequence[str]) -> dict[str, Any] | None:
    if reply is None:
        return None
    payload = reply.to_dict()
    if redact:
        payload["text_excerpt"] = redact_text(
            payload.get("text_excerpt", ""),
            max_chars=500,
            terms=redact_terms,
        )
    return payload


def _context_entry(message: Message, *, redact: bool, redact_terms: Sequence[str]) -> dict[str, Any]:
    text = (
        redact_text(message.text, max_chars=500, terms=redact_terms)
        if redact
        else message.text
    )
    return {
        "evidence_id": message.message_id,
        "sent_at": message.sent_at.astimezone(timezone.utc).isoformat(),
        "sender_pseudonym": message.sender_pseudonym,
        "kind": message.kind,
        "text": text,
    }


def lookup_evidence(
    snapshot: Snapshot,
    evidence_ids: Sequence[str],
    *,
    context_window: int = 2,
    redact: bool = False,
    redact_terms: Sequence[str] = (),
    max_items: int = 100,
) -> tuple[EvidenceRecord, ...]:
    """Resolve evidence IDs against a local immutable snapshot with optional context."""
    if not isinstance(snapshot, Snapshot):
        raise TypeError("snapshot must be a Snapshot")
    if isinstance(evidence_ids, (str, bytes)) or not isinstance(evidence_ids, Sequence):
        raise TypeError("evidence_ids must be a sequence of non-empty strings")
    if isinstance(context_window, bool) or not isinstance(context_window, int) or not 0 <= context_window <= 10:
        raise ValueError("context_window must be an integer between 0 and 10")
    if isinstance(max_items, bool) or not isinstance(max_items, int) or not 1 <= max_items <= 500:
        raise ValueError("max_items must be an integer between 1 and 500")
    if not isinstance(redact, bool):
        raise TypeError("redact must be a boolean")
    if isinstance(redact_terms, str) or not isinstance(redact_terms, Sequence):
        raise TypeError("redact_terms must be a sequence of strings")

    ordered_ids: list[str] = []
    seen: set[str] = set()
    for evidence_id in evidence_ids:
        if not isinstance(evidence_id, str) or not evidence_id:
            raise ValueError("evidence_ids must contain non-empty strings")
        if evidence_id not in seen:
            seen.add(evidence_id)
            ordered_ids.append(evidence_id)
            if len(ordered_ids) >= max_items:
                break

    top_index: dict[str, tuple[Message, int]] = {}
    child_index: dict[str, tuple[ForwardChild, str, int, datetime]] = {}
    for index, message in enumerate(snapshot.messages):
        top_index[message.message_id] = (message, index)
        stack: list[tuple[ForwardChild, datetime]] = [
            (child, message.sent_at) for child in reversed(message.forward_children)
        ]
        while stack:
            child, fallback_sent_at = stack.pop()
            sent_at = child.sent_at or fallback_sent_at
            child_index[child.child_id] = (child, message.message_id, index, sent_at)
            for nested in reversed(child.forward_children):
                stack.append((nested, sent_at))

    records: list[EvidenceRecord] = []
    for evidence_id in ordered_ids:
        if evidence_id in top_index:
            message, index = top_index[evidence_id]
            before = tuple(
                _context_entry(snapshot.messages[i], redact=redact, redact_terms=redact_terms)
                for i in range(max(0, index - context_window), index)
            )
            after = tuple(
                _context_entry(snapshot.messages[i], redact=redact, redact_terms=redact_terms)
                for i in range(index + 1, min(len(snapshot.messages), index + 1 + context_window))
            )
            text = (
                redact_text(message.text, max_chars=2000, terms=redact_terms)
                if redact
                else message.text
            )
            locator = (
                None
                if redact or message.local_evidence is None
                else message.local_evidence.to_dict()
            )
            records.append(EvidenceRecord(
                evidence_id=evidence_id,
                found=True,
                record_type="message",
                parent_message_id=None,
                sent_at=message.sent_at.astimezone(timezone.utc).isoformat(),
                sender_pseudonym=message.sender_pseudonym,
                kind=message.kind,
                text=text,
                media_refs=tuple(_render_media_ref(ref, redact=redact) for ref in message.media_refs),
                link_meta=_render_link_meta(message.link_meta, redact=redact, redact_terms=redact_terms),
                reply_to=_render_reply(message.reply_to, redact=redact, redact_terms=redact_terms),
                local_locator=locator,
                context_before=before,
                context_after=after,
                redacted=redact,
            ))
            continue

        if evidence_id in child_index:
            child, parent_id, parent_idx, sent_at = child_index[evidence_id]
            before = tuple(
                _context_entry(snapshot.messages[i], redact=redact, redact_terms=redact_terms)
                for i in range(max(0, parent_idx - context_window), parent_idx)
            )
            after = tuple(
                _context_entry(snapshot.messages[i], redact=redact, redact_terms=redact_terms)
                for i in range(parent_idx + 1, min(len(snapshot.messages), parent_idx + 1 + context_window))
            )
            text = (
                redact_text(child.text, max_chars=2000, terms=redact_terms)
                if redact
                else child.text
            )
            records.append(EvidenceRecord(
                evidence_id=evidence_id,
                found=True,
                record_type="forward_child",
                parent_message_id=parent_id,
                sent_at=sent_at.astimezone(timezone.utc).isoformat(),
                sender_pseudonym=child.sender_pseudonym,
                kind=child.kind,
                text=text,
                media_refs=tuple(_render_media_ref(ref, redact=redact) for ref in child.media_refs),
                link_meta=_render_link_meta(child.link_meta, redact=redact, redact_terms=redact_terms),
                reply_to=_render_reply(child.reply_to, redact=redact, redact_terms=redact_terms),
                local_locator=None,
                context_before=before,
                context_after=after,
                redacted=redact,
            ))
            continue

        records.append(EvidenceRecord(
            evidence_id=evidence_id,
            found=False,
            redacted=redact,
        ))
    return tuple(records)


@dataclass(frozen=True)
class TypeRepetitionMetric:
    """Per-type repetition and coverage counters with explicit denominator."""

    kind: str
    eligible: int
    analyzed: int
    unresolved: int
    coverage_ratio: float | None
    confirmed_duplicate_occurrences: int
    duplicate_rate: float | None
    clusters: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "eligible": self.eligible,
            "analyzed": self.analyzed,
            "unresolved": self.unresolved,
            "coverage_ratio": self.coverage_ratio,
            "confirmed_duplicate_occurrences": self.confirmed_duplicate_occurrences,
            "duplicate_rate": self.duplicate_rate,
            "clusters": self.clusters,
        }


@dataclass(frozen=True)
class SectionStatus:
    """Explicit availability and failure status for each report section."""

    name: str
    status: str
    reason: str | None = None
    error_type: str | None = None
    diagnostics: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.status not in ("available", "partial", "unavailable", "disabled", "failed"):
            raise ValueError("invalid section status")
        object.__setattr__(self, "diagnostics", tuple(self.diagnostics))

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "reason": self.reason,
            "error_type": self.error_type,
            "diagnostics": list(self.diagnostics),
        }


@dataclass(frozen=True)
class AnalysisReport:
    """Structured ChatLens analysis report with explicit denominators and provenance."""

    report_version: str
    run_id: str
    snapshot_id: str
    source_id: str
    account_scope: str
    group_id: str
    group_name: str | None
    time_range: Mapping[str, Any]
    timezone: str
    generated_at: str
    run_status: str
    provenance: Mapping[str, Any]
    coverage: Mapping[str, Any]
    repetition: Mapping[str, Any]
    memes: tuple[Mapping[str, Any], ...]
    media_near_candidates: tuple[Mapping[str, Any], ...]
    duplicate_clusters: Mapping[str, tuple[Mapping[str, Any], ...]]
    semantic_updates: tuple[Mapping[str, Any], ...]
    semantic_conflicts: tuple[Mapping[str, Any], ...]
    uncertain_items: Mapping[str, tuple[Mapping[str, Any], ...]]
    activity: Mapping[str, Any] | None
    topics: Mapping[str, Any] | None
    narrative: Mapping[str, Any] | None
    sections: Mapping[str, SectionStatus]
    diagnostics: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    selected_quotes: tuple[Mapping[str, Any], ...] = ()
    repeaters: tuple[Mapping[str, Any], ...] = ()
    banter: Mapping[str, Any] | None = None
    member_focus: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "time_range", _freeze_mapping(self.time_range))
        object.__setattr__(self, "provenance", _freeze_mapping(self.provenance))
        object.__setattr__(self, "coverage", _freeze_mapping(self.coverage))
        object.__setattr__(self, "repetition", _freeze_mapping(self.repetition))
        object.__setattr__(self, "memes", tuple(_freeze_mapping(item) for item in self.memes))
        object.__setattr__(
            self,
            "media_near_candidates",
            tuple(_freeze_mapping(item) for item in self.media_near_candidates),
        )
        object.__setattr__(
            self,
            "duplicate_clusters",
            MappingProxyType({
                key: tuple(_freeze_mapping(item) for item in items)
                for key, items in self.duplicate_clusters.items()
            }),
        )
        object.__setattr__(
            self,
            "semantic_updates",
            tuple(_freeze_mapping(item) for item in self.semantic_updates),
        )
        object.__setattr__(
            self,
            "semantic_conflicts",
            tuple(_freeze_mapping(item) for item in self.semantic_conflicts),
        )
        object.__setattr__(
            self,
            "uncertain_items",
            MappingProxyType({
                key: tuple(_freeze_mapping(item) for item in items)
                for key, items in self.uncertain_items.items()
            }),
        )
        if self.activity is not None:
            object.__setattr__(self, "activity", _freeze_mapping(self.activity))
        if self.topics is not None:
            object.__setattr__(self, "topics", _freeze_mapping(self.topics))
        if self.narrative is not None:
            object.__setattr__(self, "narrative", _freeze_mapping(self.narrative))
        object.__setattr__(self, "sections", MappingProxyType(dict(self.sections)))
        object.__setattr__(self, "diagnostics", tuple(self.diagnostics))
        object.__setattr__(self, "limitations", tuple(self.limitations))
        object.__setattr__(
            self,
            "selected_quotes",
            tuple(_freeze_mapping(item) for item in self.selected_quotes),
        )
        object.__setattr__(
            self,
            "repeaters",
            tuple(_freeze_mapping(item) for item in self.repeaters),
        )
        if self.banter is not None:
            object.__setattr__(self, "banter", _freeze_mapping(self.banter))
        if self.member_focus is not None:
            object.__setattr__(self, "member_focus", _freeze_mapping(self.member_focus))

    def to_dict(self) -> dict[str, Any]:
        banter_dict: dict[str, Any] | None = None
        if self.banter is not None:
            raw_entries = self.banter.get("entries", {})
            banter_dict = {
                "styles": [dict(item) for item in self.banter.get("styles", ())],
                "active_key": self.banter.get("active_key"),
                "entries": {
                    key: dict(value)
                    for key, value in raw_entries.items()
                } if isinstance(raw_entries, Mapping) else {},
            }
        return {
            "report_version": self.report_version,
            "run_id": self.run_id,
            "snapshot_id": self.snapshot_id,
            "source_id": self.source_id,
            "account_scope": self.account_scope,
            "group_id": self.group_id,
            "group_name": self.group_name,
            "time_range": dict(self.time_range),
            "timezone": self.timezone,
            "generated_at": self.generated_at,
            "run_status": self.run_status,
            "provenance": dict(self.provenance),
            "coverage": dict(self.coverage),
            "repetition": dict(self.repetition),
            "memes": [dict(item) for item in self.memes],
            "media_near_candidates": [dict(item) for item in self.media_near_candidates],
            "duplicate_clusters": {
                key: [dict(item) for item in items]
                for key, items in self.duplicate_clusters.items()
            },
            "semantic_updates": [dict(item) for item in self.semantic_updates],
            "semantic_conflicts": [dict(item) for item in self.semantic_conflicts],
            "uncertain_items": {
                key: [dict(item) for item in items]
                for key, items in self.uncertain_items.items()
            },
            "activity": dict(self.activity) if self.activity is not None else None,
            "topics": dict(self.topics) if self.topics is not None else None,
            "narrative": dict(self.narrative) if self.narrative is not None else None,
            "sections": {key: value.to_dict() for key, value in self.sections.items()},
            "diagnostics": list(self.diagnostics),
            "limitations": list(self.limitations),
            "selected_quotes": [dict(item) for item in self.selected_quotes],
            "repeaters": [
                {
                    **dict(item),
                    "by_kind": dict(item.get("by_kind", {}))
                    if isinstance(item.get("by_kind"), Mapping)
                    else {},
                    "sample_evidence_ids": list(item.get("sample_evidence_ids", ())),
                }
                for item in self.repeaters
            ],
            "banter": banter_dict,
            "member_focus": _plain_json(self.member_focus) if self.member_focus is not None else None,
        }


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return numerator / denominator


def _first_media_path(media_refs: Sequence[MediaRef]) -> str | None:
    for ref in media_refs:
        if ref.role is not MediaRole.thumbnail and ref.relative_path:
            return ref.relative_path
    return None


def _build_media_path_index(snapshot: Snapshot | None) -> dict[str, str]:
    if snapshot is None:
        return {}
    index: dict[str, str] = {}
    for message in snapshot.messages:
        if message.message_id and message.message_id not in index:
            path = _first_media_path(message.media_refs)
            if path is not None:
                index[message.message_id] = path
        stack = list(message.forward_children)
        while stack:
            child = stack.pop()
            if child.child_id and child.child_id not in index:
                child_path = _first_media_path(child.media_refs)
                if child_path is not None:
                    index[child.child_id] = child_path
            if child.forward_children:
                stack.extend(child.forward_children)
    return index


def _representative_media_path(snapshot: Snapshot | None, evidence_id: str) -> str | None:
    if snapshot is None or not evidence_id:
        return None
    for message in snapshot.messages:
        if message.message_id == evidence_id:
            return _first_media_path(message.media_refs)
        stack = list(message.forward_children)
        while stack:
            child = stack.pop()
            if child.child_id == evidence_id:
                return _first_media_path(child.media_refs)
            stack.extend(child.forward_children)
    return None


def _media_eligible_top_ids(snapshot: Snapshot) -> set[str]:
    eligible: set[str] = set()
    for message in snapshot.messages:
        for ref in message.media_refs:
            if ref.role is MediaRole.thumbnail:
                continue
            if ref.kind in _IMAGE_KINDS or (
                message.kind in _IMAGE_KINDS
                and ref.role is MediaRole.main
                and (ref.mime or "").lower().startswith("image/")
            ):
                eligible.add(message.message_id)
                break
    return eligible


def _coverage_section(record: RunRecord) -> dict[str, Any]:
    raw = dict(record.coverage)
    media_by_kind = dict(raw.get("media_by_kind", {}))
    media_totals = {key: 0 for key in _MEDIA_TOTAL_KEYS}
    for item in media_by_kind.values():
        if isinstance(item, Mapping):
            for key in _MEDIA_TOTAL_KEYS:
                media_totals[key] += int(item.get(key, 0))
    total_top = int(raw.get("total_top_level", 0))
    flags: list[str] = []
    if total_top == 0:
        flags.append("no_messages")
    for key, flag in (
        ("missing", "missing_media"),
        ("unsupported", "unsupported_media"),
        ("failed", "failed_media"),
        ("not_requested", "not_requested_media"),
    ):
        if media_totals[key]:
            flags.append(flag)
    if record.diagnostics:
        flags.append("run_diagnostics")
    status = "empty" if total_top == 0 else ("partial" if flags else "good")
    return {
        "status": status,
        "total_top_level": total_top,
        "forward_child_count": int(raw.get("forward_child_count", 0)),
        "timezone": record.timezone,
        "earliest_at": raw.get("earliest_at"),
        "latest_at": raw.get("latest_at"),
        "by_kind": dict(raw.get("by_kind", {})),
        "media_by_kind": media_by_kind,
        "media_totals": media_totals,
        "media_coverage_ratio": _rate(media_totals["readable"], media_totals["eligible"]),
        "dates_by_kind": dict(raw.get("dates_by_kind", {})),
        "media_dates_by_kind": dict(raw.get("media_dates_by_kind", {})),
        "flags": flags,
    }


def _stage_status_to_section(
    name: str,
    stage: StageRecord | None,
    *,
    disabled_reason: str | None = None,
    partial_diagnostics: Sequence[str] = (),
) -> SectionStatus:
    if stage is None:
        if disabled_reason is not None:
            return SectionStatus(name=name, status="disabled", reason=disabled_reason)
        return SectionStatus(name=name, status="unavailable", reason="stage_not_present")
    if stage.status is StageStatus.succeeded:
        diags = tuple(stage.diagnostics)
        has_partial = any(
            item.startswith(prefix)
            for item in diags
            for prefix in partial_diagnostics
        )
        return SectionStatus(
            name=name,
            status="partial" if has_partial else "available",
            reason="partial_coverage" if has_partial else None,
            diagnostics=diags,
        )
    if stage.status is StageStatus.failed:
        return SectionStatus(
            name=name,
            status="failed",
            reason="stage_failed",
            error_type=stage.error_type,
            diagnostics=stage.diagnostics,
        )
    return SectionStatus(
        name=name,
        status="unavailable",
        reason=f"stage_{stage.status.value}",
        error_type=stage.error_type,
        diagnostics=stage.diagnostics,
    )


class ReportComposer:
    """Compose a complete, honest, evidence-backed report from a RunRecord."""

    def compose(
        self,
        record: RunRecord,
        *,
        snapshot: Snapshot | None = None,
        group_name: str | None = None,
        semantic_output: Mapping[str, Any] | None = None,
        summary_output: Mapping[str, Any] | None = None,
        topic_output: Mapping[str, Any] | None = None,
        disabled_ai_stages: Sequence[str] = (),
        generated_at: str | None = None,
        focus_senders: Sequence[str] = (),
        extra_limitations: Sequence[str] = (),
    ) -> AnalysisReport:
        if not isinstance(record, RunRecord):
            raise TypeError("record must be a RunRecord")
        if isinstance(extra_limitations, (str, bytes)) or not isinstance(extra_limitations, Sequence):
            raise TypeError("extra_limitations must be a sequence of strings")
        for item in extra_limitations:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("extra_limitations must contain non-empty strings")
        if snapshot is not None:
            if not isinstance(snapshot, Snapshot):
                raise TypeError("snapshot must be a Snapshot or None")
            if snapshot.snapshot_id != record.snapshot_id:
                raise ValueError("snapshot does not match run record snapshot_id")

        stages = {stage.analyzer_id: stage for stage in record.stages}
        disabled = set(disabled_ai_stages)
        coverage = _coverage_section(record)

        media_stage = stages.get("media.duplicates")
        text_stage = stages.get("text.links.duplicates")
        retrieval_stage = stages.get("text.embedding.retrieval")
        activity_stage = stages.get("activity.stats")
        semantic_stage = stages.get("semantic.clustering")
        summary_stage = stages.get("narrative.summary")
        topic_stage = stages.get("narrative.topics")

        media_out = (
            dict(media_stage.output)
            if media_stage is not None and media_stage.status is StageStatus.succeeded
            else None
        )
        text_out = (
            dict(text_stage.output)
            if text_stage is not None and text_stage.status is StageStatus.succeeded
            else None
        )
        retrieval_out = (
            dict(retrieval_stage.output)
            if retrieval_stage is not None and retrieval_stage.status is StageStatus.succeeded
            else None
        )
        activity_out = (
            dict(activity_stage.output)
            if activity_stage is not None and activity_stage.status is StageStatus.succeeded
            else None
        )
        semantic_out = (
            dict(semantic_output)
            if semantic_output is not None
            else (
                dict(semantic_stage.output)
                if semantic_stage is not None and semantic_stage.status is StageStatus.succeeded
                else None
            )
        )
        summary_out = (
            dict(summary_output)
            if summary_output is not None
            else (
                dict(summary_stage.output)
                if summary_stage is not None and summary_stage.status is StageStatus.succeeded
                else None
            )
        )
        topic_out = (
            dict(topic_output)
            if topic_output is not None
            else (
                dict(topic_stage.output)
                if topic_stage is not None and topic_stage.status is StageStatus.succeeded
                else None
            )
        )

        # Per-type metrics & explicit denominators
        by_type: dict[str, dict[str, Any]] = {}
        if media_out is not None:
            mcov = media_out.get("coverage", {})
            m_eligible = int(mcov.get("eligible", 0))
            m_analyzed = int(mcov.get("analyzed", 0))
            m_confirmed = int(mcov.get("confirmed_duplicate_occurrences", 0))
            by_type["media"] = TypeRepetitionMetric(
                kind="media",
                eligible=m_eligible,
                analyzed=m_analyzed,
                unresolved=max(0, m_eligible - m_analyzed),
                coverage_ratio=_rate(m_analyzed, m_eligible),
                confirmed_duplicate_occurrences=m_confirmed,
                duplicate_rate=_rate(m_confirmed, m_analyzed),
                clusters=int(mcov.get("exact_clusters", 0)),
            ).to_dict()

        if text_out is not None:
            tcov = text_out.get("coverage", {})
            t_eligible = int(tcov.get("text_eligible", 0))
            t_analyzed = int(tcov.get("text_analyzed", 0))
            t_unresolved = int(tcov.get("text_blank", 0)) + int(tcov.get("text_placeholder", 0))
            t_confirmed = int(tcov.get("text_duplicate_occurrences", 0))
            by_type["text"] = TypeRepetitionMetric(
                kind="text",
                eligible=t_eligible,
                analyzed=t_analyzed,
                unresolved=t_unresolved,
                coverage_ratio=_rate(t_analyzed, t_eligible),
                confirmed_duplicate_occurrences=t_confirmed,
                duplicate_rate=_rate(t_confirmed, t_analyzed),
                clusters=int(tcov.get("text_clusters", 0)),
            ).to_dict()

            l_eligible = int(tcov.get("link_eligible", 0))
            l_analyzed = int(tcov.get("link_analyzed", 0))
            l_unresolved = max(0, l_eligible - l_analyzed)
            l_confirmed = int(tcov.get("link_duplicate_occurrences", 0))
            by_type["link"] = TypeRepetitionMetric(
                kind="link",
                eligible=l_eligible,
                analyzed=l_analyzed,
                unresolved=l_unresolved,
                coverage_ratio=_rate(l_analyzed, l_eligible),
                confirmed_duplicate_occurrences=l_confirmed,
                duplicate_rate=_rate(l_confirmed, l_analyzed),
                clusters=int(tcov.get("link_clusters", 0)),
            ).to_dict()

            f_eligible = int(tcov.get("forward_eligible", 0))
            f_analyzed = int(tcov.get("forward_analyzed", 0))
            f_unresolved = max(0, f_eligible - f_analyzed)
            f_confirmed = int(tcov.get("forward_duplicate_occurrences", 0))
            by_type["forward"] = TypeRepetitionMetric(
                kind="forward",
                eligible=f_eligible,
                analyzed=f_analyzed,
                unresolved=f_unresolved,
                coverage_ratio=_rate(f_analyzed, f_eligible),
                confirmed_duplicate_occurrences=f_confirmed,
                duplicate_rate=_rate(f_confirmed, f_analyzed),
                clusters=int(tcov.get("forward_clusters", 0)),
            ).to_dict()

        if semantic_out is not None:
            scov = semantic_out.get("coverage", {})
            s_eligible = int(scov.get("candidates_selected", 0))
            s_analyzed = int(scov.get("decisions", 0))
            s_unresolved = int(scov.get("uncertain_edges", 0)) + int(
                scov.get("skipped_after_fatal_error", 0)
            )
            s_confirmed = int(scov.get("confirmed_duplicate_occurrences", 0))
            s_clusters = sum(
                1
                for item in semantic_out.get("clusters", ())
                if isinstance(item, Mapping) and not item.get("review_required")
            )
            by_type["semantic"] = TypeRepetitionMetric(
                kind="semantic",
                eligible=s_eligible,
                analyzed=s_analyzed,
                unresolved=s_unresolved,
                coverage_ratio=_rate(s_analyzed, s_eligible),
                confirmed_duplicate_occurrences=s_confirmed,
                duplicate_rate=_rate(s_confirmed, s_analyzed),
                clusters=s_clusters,
            ).to_dict()

        # Memes & near candidates
        memes: list[dict[str, Any]] = []
        media_exact_clusters: list[dict[str, Any]] = []
        media_near_candidates: list[dict[str, Any]] = []
        media_near_uncertain: list[dict[str, Any]] = []
        if media_out is not None:
            clusters = media_out.get("clusters", ())
            media_path_index = _build_media_path_index(snapshot) if clusters else {}
            for cluster in clusters:
                if not isinstance(cluster, Mapping):
                    continue
                rep_id = str(cluster.get("representative_evidence_id", ""))
                occ = int(cluster.get("occurrence_count", 0))
                relation = str(cluster.get("relation", ""))
                entry = {
                    "cluster_id": str(cluster.get("cluster_id", "")),
                    "relation": relation,
                    "media_kinds": list(cluster.get("media_kinds", ())),
                    "reuse_frequency": occ,
                    "duplicate_occurrences": max(0, occ - 1) if relation == "exact_duplicate" else 0,
                    "unique_sender_count": int(cluster.get("unique_sender_count", 0)),
                    "first_seen": cluster.get("first_seen"),
                    "last_seen": cluster.get("last_seen"),
                    "representative_evidence_id": rep_id,
                    "member_evidence_ids": list(cluster.get("member_evidence_ids", ())),
                    "member_ids_truncated": bool(cluster.get("member_ids_truncated", False)),
                    "caption_variant_count": int(cluster.get("caption_variant_count", 1)),
                    "thumbnail_relative_path": media_path_index.get(rep_id),
                }
                memes.append(entry)
                if relation == "exact_duplicate":
                    media_exact_clusters.append(entry)
            memes.sort(key=lambda item: (-item["reuse_frequency"], str(item["first_seen"] or ""), item["cluster_id"]))

            for candidate in media_out.get("candidates", ()):
                if not isinstance(candidate, Mapping):
                    continue
                copied = dict(candidate)
                media_near_candidates.append(copied)
                if copied.get("relation") == "uncertain":
                    media_near_uncertain.append(copied)

        # Text, link & forward clusters
        text_exact_clusters: list[dict[str, Any]] = []
        short_phrase_clusters: list[dict[str, Any]] = []
        link_exact_clusters: list[dict[str, Any]] = []
        forward_exact_clusters: list[dict[str, Any]] = []
        if text_out is not None:
            for cluster in text_out.get("clusters", ()):
                if not isinstance(cluster, Mapping):
                    continue
                copied = dict(cluster)
                content_kind = copied.get("content_kind")
                if content_kind == "link":
                    link_exact_clusters.append(copied)
                elif content_kind == "forward":
                    forward_exact_clusters.append(copied)
                else:
                    text_exact_clusters.append(copied)
            for cluster in text_out.get("short_phrase_clusters", ()):
                if isinstance(cluster, Mapping):
                    short_phrase_clusters.append(dict(cluster))

        # Semantic clusters, updates, conflicts, uncertain
        semantic_clusters: list[dict[str, Any]] = []
        semantic_updates: list[dict[str, Any]] = []
        semantic_conflicts: list[dict[str, Any]] = []
        semantic_uncertain: list[dict[str, Any]] = []
        review_clusters: list[dict[str, Any]] = []
        if semantic_out is not None:
            for cluster in semantic_out.get("clusters", ()):
                if not isinstance(cluster, Mapping):
                    continue
                copied = dict(cluster)
                semantic_clusters.append(copied)
                if copied.get("review_required"):
                    review_clusters.append(copied)
            for edge in semantic_out.get("edges", ()):
                if not isinstance(edge, Mapping):
                    continue
                copied = dict(edge)
                relation = copied.get("relation")
                if relation == "same_event_with_update":
                    semantic_updates.append(copied)
                elif relation == "contradictory":
                    semantic_conflicts.append(copied)
                elif copied.get("status") == "uncertain" or relation == "uncertain":
                    semantic_uncertain.append(copied)

        # Overall top-level repetition without double counting
        overall_eligible: int | None = None
        overall_analyzed: int | None = None
        overall_confirmed: int | None = None
        overall_rate: float | None = None
        overall_coverage: float | None = None
        report_diagnostics = list(record.diagnostics)

        if snapshot is not None:
            top_ids = {message.message_id for message in snapshot.messages}
            eligible_union: set[str] = set()
            analyzed_union: set[str] = set()
            confirmed_dup_top_ids: set[str] = set()

            if media_out is not None and media_stage is not None:
                eligible_union |= _media_eligible_top_ids(snapshot)
                analyzed_union |= (top_ids & set(media_stage.evidence_ids))
                for cluster in media_exact_clusters:
                    rep = cluster.get("representative_evidence_id")
                    members = set(cluster.get("member_evidence_ids", ()))
                    if rep:
                        analyzed_union.add(rep) if rep in top_ids else None
                        members.discard(rep)
                    for member_id in members:
                        if member_id in top_ids:
                            analyzed_union.add(member_id)
                            confirmed_dup_top_ids.add(member_id)

            if text_out is not None and text_stage is not None:
                for message in snapshot.messages:
                    if (
                        message.kind == "text"
                        or message.link_meta is not None
                        or message.kind in ("link", "miniprogram")
                        or (
                            message.kind == "chatrecord"
                            and not message.forward_truncated
                            and bool(message.forward_children)
                        )
                    ):
                        eligible_union.add(message.message_id)
                analyzed_union |= (top_ids & set(text_stage.evidence_ids))
                for cluster in (*text_exact_clusters, *link_exact_clusters, *forward_exact_clusters):
                    rep = cluster.get("representative_evidence_id")
                    members = set(cluster.get("member_evidence_ids", ()))
                    if rep:
                        if rep in top_ids:
                            analyzed_union.add(rep)
                        members.discard(rep)
                    for member_id in members:
                        if member_id in top_ids:
                            analyzed_union.add(member_id)
                            confirmed_dup_top_ids.add(member_id)

            if semantic_out is not None:
                for edge in semantic_out.get("edges", ()):
                    if not isinstance(edge, Mapping):
                        continue
                    for key in ("left_evidence_id", "right_evidence_id"):
                        eid = edge.get(key)
                        if isinstance(eid, str) and eid in top_ids:
                            eligible_union.add(eid)
                            if edge.get("reason") not in ("unknown_evidence", "empty_text"):
                                analyzed_union.add(eid)
                for cluster in semantic_clusters:
                    if cluster.get("review_required"):
                        continue
                    rep = cluster.get("representative_evidence_id")
                    members = set(cluster.get("member_evidence_ids", ()))
                    if rep:
                        members.discard(rep)
                    for member_id in members:
                        if member_id in top_ids:
                            analyzed_union.add(member_id)
                            confirmed_dup_top_ids.add(member_id)

            overall_eligible = len(eligible_union)
            overall_analyzed = len(analyzed_union)
            overall_confirmed = len(confirmed_dup_top_ids)
            overall_rate = _rate(overall_confirmed, overall_analyzed)
            overall_coverage = _rate(overall_analyzed, overall_eligible)
        else:
            report_diagnostics.append("overall_rate_requires_snapshot")

        tcov = (text_out or {}).get("coverage", {})
        mcov = (media_out or {}).get("coverage", {})
        scov = (semantic_out or {}).get("coverage", {})
        repetition = {
            "overall": {
                "eligible_messages": overall_eligible,
                "analyzed_messages": overall_analyzed,
                "coverage_ratio": overall_coverage,
                "confirmed_duplicate_messages": overall_confirmed,
                "duplicate_rate": overall_rate,
                "denominator_note": (
                    "eligible_analyzed_top_level_union_without_double_counting"
                    if snapshot is not None
                    else "snapshot_unavailable"
                ),
            },
            "by_type": by_type,
            "separate_counts": {
                "short_phrase_duplicate_occurrences": int(
                    tcov.get("short_phrase_duplicate_occurrences", 0)
                ),
                "meme_template_clusters": int(mcov.get("template_clusters", 0)),
                "meme_template_occurrences": int(mcov.get("template_occurrences", 0)),
                "near_duplicate_candidates": sum(
                    1
                    for item in media_near_candidates
                    if item.get("relation") == "near_duplicate"
                ),
                "same_event_update_count": len(semantic_updates),
                "contradictory_count": len(semantic_conflicts),
                "uncertain_count": len(media_near_uncertain) + len(semantic_uncertain),
                "review_required_duplicate_occurrences": int(
                    scov.get("review_required_duplicate_occurrences", 0)
                ),
            },
        }

        activity_section: dict[str, Any] | None = None
        if activity_out is not None:
            activity_section = {
                "activity": dict(activity_out.get("activity", {})),
                "coverage": dict(activity_out.get("coverage", {})),
            }

        topic_section: dict[str, Any] | None = None
        if topic_out is not None:
            topic_section = {
                "topics": list(topic_out.get("topics", ())),
                "coverage": dict(topic_out.get("coverage", {})),
                "usage": dict(topic_out.get("usage", {})),
                "model_ids": list(topic_out.get("model_ids", ())),
                "prompt_versions": dict(topic_out.get("prompt_versions", {})),
                "prompt_hashes": dict(topic_out.get("prompt_hashes", {})),
                "diagnostics": list(topic_out.get("diagnostics", ())),
            }

        narrative_section: dict[str, Any] | None = None
        if summary_out is not None:
            narrative_section = {
                "objective": summary_out.get("objective", ""),
                "roast": summary_out.get("roast", ""),
                "topics": list(summary_out.get("topics", ())),
                "claims": list(summary_out.get("claims", ())),
                "facts": list(summary_out.get("facts", ())),
                "quotes": list(summary_out.get("quotes", ())),
                "evidence_ids": list(summary_out.get("evidence_ids", ())),
                "coverage": dict(summary_out.get("coverage", {})),
                "usage": dict(summary_out.get("usage", {})),
                "model_ids": list(summary_out.get("model_ids", ())),
                "prompt_versions": dict(summary_out.get("prompt_versions", {})),
                "prompt_hashes": dict(summary_out.get("prompt_hashes", {})),
                "diagnostics": list(summary_out.get("diagnostics", ())),
            }

        sections = {
            "coverage": SectionStatus(
                name="coverage",
                status="available" if coverage["status"] == "good" else "partial",
                reason=None if coverage["status"] == "good" else f"coverage_{coverage['status']}",
                diagnostics=tuple(coverage["flags"]),
            ),
            "media_duplicates": _stage_status_to_section(
                "media_duplicates",
                media_stage,
                partial_diagnostics=("near_detection_skipped:", "near_pair_limit_reached:", "clusters_truncated:"),
            ),
            "text_links_duplicates": _stage_status_to_section(
                "text_links_duplicates",
                text_stage,
                partial_diagnostics=("clusters_truncated:", "short_phrase_clusters_truncated:"),
            ),
            "embedding_retrieval": _stage_status_to_section(
                "embedding_retrieval",
                retrieval_stage,
                partial_diagnostics=("items_truncated:", "candidates_truncated:", "comparisons_truncated:"),
            ),
            "activity": _stage_status_to_section(
                "activity",
                activity_stage,
                partial_diagnostics=("invalid_timezone_fallback", "dates_truncated:", "senders_truncated:"),
            ),
            "jev": (
                SectionStatus(name="jev", status="available")
                if semantic_output is not None and semantic_stage is None
                else _stage_status_to_section(
                    "jev",
                    semantic_stage,
                    disabled_reason="not_enabled" if "jev" in disabled or semantic_stage is None else None,
                    partial_diagnostics=("candidates_truncated:", "decision_stopped:", "review_required_clusters:"),
                )
            ),
            "objective_roast": (
                SectionStatus(name="objective_roast", status="available")
                if summary_output is not None and summary_stage is None
                else _stage_status_to_section(
                    "objective_roast",
                    summary_stage,
                    disabled_reason=(
                        "not_enabled"
                        if "objective_roast" in disabled or summary_stage is None
                        else None
                    ),
                    partial_diagnostics=("messages_truncated:", "chunks_truncated", "style_skipped", "partial_chunk_failures:"),
                )
            ),
            "topics": (
                SectionStatus(name="topics", status="available")
                if topic_output is not None and topic_stage is None
                else _stage_status_to_section(
                    "topics",
                    topic_stage,
                    disabled_reason="not_enabled" if "topics" in disabled or topic_stage is None else None,
                    partial_diagnostics=("messages_truncated:", "chunks_truncated", "topics_truncated:", "partial_chunk_failures:"),
                )
            ),
        }

        limitations: list[str] = []
        if coverage["status"] != "good":
            limitations.append(
                f"media_or_snapshot_coverage_{coverage['status']}: "
                f"missing={coverage['media_totals']['missing']}, "
                f"unsupported={coverage['media_totals']['unsupported']}, "
                f"failed={coverage['media_totals']['failed']}, "
                f"not_requested={coverage['media_totals']['not_requested']}"
            )
        if media_out is not None and str(mcov.get("near_detection", "")).startswith("skipped:"):
            limitations.append(str(mcov["near_detection"]))
        if activity_out is not None and activity_out.get("activity", {}).get("timezone_fallback"):
            limitations.append("activity_timezone_fell_back_to_utc")
        for key in ("jev", "objective_roast", "topics"):
            sec = sections[key]
            if sec.status in ("disabled", "failed", "unavailable"):
                limitations.append(f"{key}_{sec.status}:{sec.error_type or sec.reason or 'unavailable'}")
        if review_clusters:
            limitations.append(f"semantic_clusters_requiring_review:{len(review_clusters)}")
        limitations.extend(item.strip() for item in extra_limitations)
        limitations.append("pseudonymization_is_not_anonymization_review_before_sharing")

        for stage in record.stages:
            for item in stage.diagnostics:
                if item not in report_diagnostics:
                    report_diagnostics.append(item)

        stage_outputs_map: dict[str, Mapping[str, Any]] = {}
        if media_out is not None:
            stage_outputs_map["media.duplicates"] = media_out
        if text_out is not None:
            stage_outputs_map["text.links.duplicates"] = text_out
        if semantic_out is not None:
            stage_outputs_map["semantic.clustering"] = semantic_out
        if activity_out is not None:
            stage_outputs_map["activity.stats"] = activity_out
        repeaters = extract_repeaters(stage_outputs_map, limit=20)
        duplicate_clusters_map = {
            "media": tuple(media_exact_clusters),
            "text": tuple(text_exact_clusters),
            "short_phrases": tuple(short_phrase_clusters),
            "links": tuple(link_exact_clusters),
            "forwards": tuple(forward_exact_clusters),
            "semantic": tuple(semantic_clusters),
        }
        normalized_focus = tuple(
            dict.fromkeys(
                sender.strip()
                for sender in focus_senders
                if isinstance(sender, str) and sender.strip() and sender.strip() != "system"
            )
        )
        member_focus: dict[str, Any] | None = None
        if normalized_focus and snapshot is not None:
            member_focus = compute_member_focus(
                snapshot,
                duplicate_clusters=duplicate_clusters_map,
                short_phrase_clusters=short_phrase_clusters,
                focus_senders=normalized_focus,
                eligible_top_ids=eligible_union,
                analyzed_top_ids=analyzed_union,
            )

        banter_entries: dict[str, dict[str, Any]] = {}
        active_banter_key: str | None = None
        if narrative_section is not None:
            initial_roast = narrative_section.get("roast")
            if isinstance(initial_roast, str) and initial_roast.strip():
                roast_models = narrative_section.get("model_ids") or ()
                prompt_versions_map = narrative_section.get("prompt_versions") or {}
                prompt_hashes_map = narrative_section.get("prompt_hashes") or {}
                banter_entries["group:playful"] = {
                    "key": "group:playful",
                    "style": "playful",
                    "style_label": BANTER_STYLES["playful"]["label"],
                    "target_type": "group",
                    "target_sender": None,
                    "text": initial_roast,
                    "model_id": roast_models[-1] if roast_models else None,
                    "prompt_version": prompt_versions_map.get("style"),
                    "prompt_hash": prompt_hashes_map.get("style"),
                    "source": "summary",
                }
                active_banter_key = "group:playful"
        banter_section = {
            "styles": [
                {"id": key, "label": value["label"]}
                for key, value in BANTER_STYLES.items()
            ],
            "active_key": active_banter_key,
            "entries": banter_entries,
        }

        provenance = {
            "config_version": record.config_version,
            "provider": record.provider,
            "model_id": record.model_id,
            "prompt_version": record.prompt_version,
            "prompt_hash": record.prompt_hash,
            "stage_versions": {
                stage.analyzer_id: stage.version
                for stage in record.stages
            },
        }
        report = AnalysisReport(
            report_version=REPORT_VERSION,
            run_id=record.run_id,
            snapshot_id=record.snapshot_id,
            source_id=record.source_id,
            account_scope=record.account_scope,
            group_id=record.group_id,
            group_name=group_name,
            time_range=record.time_range.to_dict(),
            timezone=record.timezone,
            generated_at=generated_at or _iso_now(),
            run_status=record.status.value,
            provenance=provenance,
            coverage=coverage,
            repetition=repetition,
            memes=tuple(memes),
            media_near_candidates=tuple(media_near_candidates),
            duplicate_clusters=duplicate_clusters_map,
            semantic_updates=tuple(semantic_updates),
            semantic_conflicts=tuple(semantic_conflicts),
            uncertain_items={
                "media_near": tuple(media_near_uncertain),
                "semantic": tuple(semantic_uncertain),
                "review_required_clusters": tuple(review_clusters),
            },
            activity=activity_section,
            topics=topic_section,
            narrative=narrative_section,
            sections=sections,
            diagnostics=tuple(report_diagnostics),
            limitations=tuple(dict.fromkeys(limitations)),
            repeaters=repeaters,
            banter=banter_section,
            member_focus=member_focus,
        )
        # Verify strict JSON serializability (no NaN/Infinity).
        json.dumps(report.to_dict(), ensure_ascii=False, allow_nan=False)
        return report
