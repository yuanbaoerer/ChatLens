"""GUI-facing workflow facade for ChatLens.

This module is the typed seam between the existing pywebview bridge and the
analysis service. It deliberately contains no HTTP server, no GUI toolkit and no
detector logic: the bridge only forwards typed actions.

It wires group selection, date-range coverage preview, explicit consent,
background start, progress polling, cancellation, optional opt-in AI stages
(Jev semantic clustering, objective/roast summary, and topic labeling when
configured), report composition/caching, evidence lookup, and redacted export.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any
from PIL import Image, ImageOps, UnidentifiedImageError

from analytics.adapters.base import ChatSourceAdapter
from analytics.analysis_service import AnalysisService
from analytics.analysis_store import RunRecord, RunStatus, StageRecord, StageStatus
from analytics.analyzer import AnalysisContext, Analyzer
from analytics.analyzers.ai_stages import (
    SemanticDecisionAnalyzer,
    SummaryAnalyzer,
    TopicAnalyzer,
)
from analytics.analyzers.embedding_retrieval import EmbeddingRetrievalAnalyzer
from analytics.media_limits import (
    MAX_IMAGE_TOTAL_PIXELS,
    MAX_MEDIA_FILE_BYTES,
    SUPPORTED_IMAGE_FORMATS,
)
from analytics.models import GroupInfo, MediaRef, MediaRole, MediaStatus, Snapshot, TimeRange
from analytics.periods import (
    PeriodError,
    PeriodKind,
    ReportPeriod,
    list_periods,
    period_for,
)
from analytics.privacy import (
    ensure_private_directory,
    ensure_private_file,
    redact_text,
    resolve_safe_path,
)
from analytics.prompts import BANTER_STYLES, banter_prompt_hash
from analytics.providers.decision import DecisionPolicy, DecisionProvider
from analytics.providers.generation import GenerationError, GenerationProvider
from analytics.reporting.export import (
    ExportOptions,
    RedactionPreview,
    export_report_html,
    export_report_json,
    export_report_png,
    preview_export as build_export_preview,
    write_report_export,
)
from analytics.reporting.report import (
    REPORT_VERSION,
    AnalysisReport,
    EvidenceRecord,
    ReportComposer,
    _plain_json,
    lookup_evidence,
)
from analytics.reporting.quotes import SourceQuote, select_source_quotes
from analytics.reporting.summary import (
    SummaryComposer,
    SummaryError,
    build_facts_from_records,
)

AI_STAGES = ("jev", "objective_roast", "topics", "embedding")
_AI_STAGE_ANALYZER_IDS = {
    "jev": "semantic.clustering",
    "objective_roast": "narrative.summary",
    "topics": "narrative.topics",
}
_MEDIA_TOTAL_KEYS = ("eligible", "readable", "missing", "unsupported", "failed", "not_requested")
_QUOTE_SELECTION_FILE = "selected-quotes.json"
_BANTER_CACHE_FILE = "banter-cache.json"
_FOCUS_SENDERS_FILE = "focus-senders.json"
# Bump when member-focus semantics or report schema change.
_MEMBER_FOCUS_CACHE_FILE = "member-focus-cache.json"
_MEMBER_FOCUS_CACHE_VERSION = "member-focus-v1"
_MAX_FOCUS_SENDERS = 50
_DEFAULT_MEMBER_CACHE_TTL_SECONDS = 15.0
_DEFAULT_MAX_MEMBER_CACHE_ENTRIES = 32
_MAX_REPORT_CACHE = 4
_MAX_PNG_PREVIEW_CACHE = 4
_MEDIA_PREVIEW_IMAGE_KINDS = frozenset({"image", "emoji", "sticker"})


class WorkflowError(RuntimeError):
    """Base class for GUI workflow failures."""


class WorkflowPreviewExpired(WorkflowError):
    """Raised when a preview is missing, expired or already consumed."""


class WorkflowConsentRequired(WorkflowError):
    """Raised when a start request has not recorded explicit consent."""


class WorkflowUnavailable(WorkflowError):
    """Raised when a requested stage is not wired in this build."""


class WorkflowRunNotFound(WorkflowError):
    """Raised when a run ID is unknown to the analysis store."""


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat() if value is not None else None


def _bounded_int(name: str, value: Any, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer between {minimum} and {maximum}")
    return value

def _stage_cache_fingerprint(stage: StageRecord) -> tuple[Any, ...]:
    output_digest = hashlib.sha256(
        json.dumps(
            dict(stage.output),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    return (
        stage.analyzer_id,
        stage.status.value,
        stage.error_type,
        stage.diagnostics,
        len(stage.evidence_ids),
        output_digest,
    )



def _normalize_focus_senders(
    value: Any,
    *,
    error_cls: type[Exception] = ValueError,
) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise error_cls("focus_senders must be a sequence of strings")
    ordered: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise error_cls("focus_senders must contain non-empty strings")
        cleaned = item.strip()
        if cleaned == "system":
            raise error_cls("focus_senders cannot include system")
        if cleaned not in seen:
            seen.add(cleaned)
            ordered.append(cleaned)
        if len(ordered) > _MAX_FOCUS_SENDERS:
            raise error_cls(f"focus_senders can include at most {_MAX_FOCUS_SENDERS} members")
    return tuple(ordered)


def _text_evidence_ids(snapshot: Snapshot, limit: int) -> Iterator[str]:
    """Yield at most ``limit`` text evidence IDs in snapshot order."""
    emitted = 0
    for message in snapshot.messages:
        if emitted >= limit:
            break
        stack = [(
            message.message_id,
            message.kind,
            message.text,
            message.forward_children,
        )]
        while stack and emitted < limit:
            evidence_id, kind, text, children = stack.pop()
            if kind == "text" and isinstance(text, str) and text.strip():
                yield evidence_id
                emitted += 1
            for child in reversed(children):
                stack.append((child.child_id, child.kind, child.text, child.forward_children))


def _unique_export_path(target: Path, name: str, format: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name)
    safe = safe.strip("._-")[:60] or "report"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    for index in range(1, 1001):
        suffix = "" if index == 1 else f"-{index}"
        candidate = target / f"ChatLens-{safe}-{stamp}{suffix}.{format}"
        if not candidate.exists():
            return candidate
    raise WorkflowError("could not choose a unique export filename")


@dataclass(frozen=True)
class WorkflowOptions:
    """User-selected workflow options; consent is explicitly opt-in."""

    consent: bool = False
    include_forward_children: bool = False
    ai_stages: tuple[str, ...] = ()
    focus_senders: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.consent, bool):
            raise ValueError("consent must be a boolean")
        if not isinstance(self.include_forward_children, bool):
            raise ValueError("include_forward_children must be a boolean")
        if isinstance(self.ai_stages, str) or not isinstance(self.ai_stages, Sequence):
            raise ValueError("ai_stages must be a sequence of stage names")
        stages: list[str] = []
        for stage in self.ai_stages:
            if not isinstance(stage, str) or stage not in AI_STAGES:
                raise ValueError("ai_stages contains an unknown stage")
            if stage in stages:
                raise ValueError("ai_stages contains a duplicate stage")
            stages.append(stage)
        object.__setattr__(self, "ai_stages", tuple(stages))
        object.__setattr__(
            self,
            "focus_senders",
            _normalize_focus_senders(self.focus_senders, error_cls=ValueError),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "consent": self.consent,
            "include_forward_children": self.include_forward_children,
            "ai_stages": list(self.ai_stages),
            "focus_senders": list(self.focus_senders),
        }


@dataclass(frozen=True)
class GroupOption:
    source_id: str
    account_scope: str
    group_id: str
    display_name: str
    message_count_hint: int | None = None
    last_active_at: int | None = None

    def __post_init__(self) -> None:
        for name in ("source_id", "account_scope", "group_id", "display_name"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} must be a non-empty string")
        if self.message_count_hint is not None and (
            isinstance(self.message_count_hint, bool)
            or not isinstance(self.message_count_hint, int)
            or self.message_count_hint < 0
        ):
            raise ValueError("message_count_hint must be a non-negative integer or None")
        if self.last_active_at is not None and (
            isinstance(self.last_active_at, bool)
            or not isinstance(self.last_active_at, int)
            or self.last_active_at < 0
        ):
            raise ValueError("last_active_at must be a non-negative integer or None")

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "account_scope": self.account_scope,
            "group_id": self.group_id,
            "display_name": self.display_name,
            "message_count_hint": self.message_count_hint,
            "last_active_at": self.last_active_at,
        }


@dataclass(frozen=True)
class CoverageQuality:
    """Coverage preview with explicit missing/unsupported/failed media counts."""

    status: str
    total_top_level: int
    forward_child_count: int
    timezone: str
    earliest_at: str | None
    latest_at: str | None
    by_kind: Mapping[str, int]
    media_by_kind: Mapping[str, Mapping[str, int]]
    media_totals: Mapping[str, int]
    media_coverage_ratio: float | None
    dates_by_kind: Mapping[str, Mapping[str, str | None]]
    media_dates_by_kind: Mapping[str, Mapping[str, str | None]]
    flags: tuple[str, ...] = ()
    snapshot_diagnostics: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.status not in ("good", "partial", "empty"):
            raise ValueError("status must be good, partial or empty")
        object.__setattr__(self, "by_kind", MappingProxyType(dict(self.by_kind)))
        object.__setattr__(
            self,
            "media_by_kind",
            MappingProxyType({
                key: MappingProxyType(dict(value)) for key, value in self.media_by_kind.items()
            }),
        )
        object.__setattr__(self, "media_totals", MappingProxyType(dict(self.media_totals)))
        object.__setattr__(
            self,
            "dates_by_kind",
            MappingProxyType({
                key: MappingProxyType(dict(value)) for key, value in self.dates_by_kind.items()
            }),
        )
        object.__setattr__(
            self,
            "media_dates_by_kind",
            MappingProxyType({
                key: MappingProxyType(dict(value)) for key, value in self.media_dates_by_kind.items()
            }),
        )
        object.__setattr__(self, "flags", tuple(self.flags))
        object.__setattr__(self, "snapshot_diagnostics", tuple(self.snapshot_diagnostics))

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "total_top_level": self.total_top_level,
            "forward_child_count": self.forward_child_count,
            "timezone": self.timezone,
            "earliest_at": self.earliest_at,
            "latest_at": self.latest_at,
            "by_kind": dict(self.by_kind),
            "media_by_kind": {key: dict(value) for key, value in self.media_by_kind.items()},
            "media_totals": dict(self.media_totals),
            "media_coverage_ratio": self.media_coverage_ratio,
            "dates_by_kind": {key: dict(value) for key, value in self.dates_by_kind.items()},
            "media_dates_by_kind": {
                key: dict(value) for key, value in self.media_dates_by_kind.items()
            },
            "flags": list(self.flags),
            "snapshot_diagnostics": list(self.snapshot_diagnostics),
        }


@dataclass(frozen=True)
class ConsentPreview:
    required: bool
    destination: str
    network_required: bool
    data_categories: tuple[str, ...]
    providers: tuple[str, ...]
    requested_ai_stages: tuple[str, ...]
    available_ai_stages: tuple[str, ...]
    estimated_calls: int
    estimated_input_tokens: int
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "data_categories", tuple(self.data_categories))
        object.__setattr__(self, "providers", tuple(self.providers))
        object.__setattr__(self, "requested_ai_stages", tuple(self.requested_ai_stages))
        object.__setattr__(self, "available_ai_stages", tuple(self.available_ai_stages))
        object.__setattr__(self, "warnings", tuple(self.warnings))
        for name in ("destination",):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} must be a non-empty string")
        for name in ("estimated_calls", "estimated_input_tokens"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")

    def to_dict(self) -> dict[str, Any]:
        return {
            "required": self.required,
            "destination": self.destination,
            "network_required": self.network_required,
            "data_categories": list(self.data_categories),
            "providers": list(self.providers),
            "requested_ai_stages": list(self.requested_ai_stages),
            "available_ai_stages": list(self.available_ai_stages),
            "estimated_calls": self.estimated_calls,
            "estimated_input_tokens": self.estimated_input_tokens,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class WorkflowPreview:
    preview_id: str
    group: GroupOption
    time_range: TimeRange
    snapshot_id: str
    coverage: CoverageQuality
    consent: ConsentPreview
    created_at: str
    expires_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "preview_id": self.preview_id,
            "group": self.group.to_dict(),
            "time_range": self.time_range.to_dict(),
            "snapshot_id": self.snapshot_id,
            "coverage": self.coverage.to_dict(),
            "consent": self.consent.to_dict(),
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }


@dataclass(frozen=True)
class PeriodPreview:
    """A selected historical period plus the normal consent preview."""

    period: ReportPeriod
    preview: WorkflowPreview

    def __post_init__(self) -> None:
        if not isinstance(self.period, ReportPeriod):
            raise TypeError("period must be a ReportPeriod")
        if not isinstance(self.preview, WorkflowPreview):
            raise TypeError("preview must be a WorkflowPreview")

    def to_dict(self) -> dict[str, Any]:
        return {
            "period": self.period.to_dict(),
            "preview": self.preview.to_dict(),
        }


@dataclass(frozen=True)
class RunStageView:
    index: int
    analyzer_id: str
    version: str
    status: StageStatus
    progress: float
    progress_message: str | None = None
    error_type: str | None = None
    diagnostics: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "analyzer_id": self.analyzer_id,
            "version": self.version,
            "status": self.status.value,
            "progress": self.progress,
            "progress_message": self.progress_message,
            "error_type": self.error_type,
            "diagnostics": list(self.diagnostics),
        }


@dataclass(frozen=True)
class RunView:
    run_id: str
    snapshot_id: str
    group_id: str
    status: RunStatus
    progress: float
    current_stage: str | None
    can_cancel: bool
    stages: tuple[RunStageView, ...]
    coverage: Mapping[str, Any]
    diagnostics: tuple[str, ...] = ()
    created_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "stages", tuple(self.stages))
        object.__setattr__(self, "coverage", MappingProxyType(dict(self.coverage)))
        object.__setattr__(self, "diagnostics", tuple(self.diagnostics))
        if not 0.0 <= float(self.progress) <= 1.0:
            raise ValueError("progress must be between 0 and 1")

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "snapshot_id": self.snapshot_id,
            "group_id": self.group_id,
            "status": self.status.value,
            "progress": self.progress,
            "current_stage": self.current_stage,
            "can_cancel": self.can_cancel,
            "stages": [stage.to_dict() for stage in self.stages],
            "coverage": dict(self.coverage),
            "diagnostics": list(self.diagnostics),
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


@dataclass(frozen=True)
class _PreviewEntry:
    snapshot: Snapshot
    options: WorkflowOptions
    preview: WorkflowPreview
    expires_at: datetime


def _coverage_quality(snapshot: Snapshot) -> CoverageQuality:
    coverage = snapshot.coverage
    media_by_kind = {
        kind: type_coverage.to_dict()
        for kind, type_coverage in sorted(coverage.media_by_kind.items())
    }
    media_totals = {key: 0 for key in _MEDIA_TOTAL_KEYS}
    for values in media_by_kind.values():
        for key in media_totals:
            media_totals[key] += int(values.get(key, 0))
    eligible = media_totals["eligible"]
    readable = media_totals["readable"]
    ratio = readable / eligible if eligible else None
    flags: list[str] = []
    if coverage.total_top_level == 0:
        flags.append("no_messages")
    if media_totals["missing"]:
        flags.append("missing_media")
    if media_totals["unsupported"]:
        flags.append("unsupported_media")
    if media_totals["failed"]:
        flags.append("failed_media")
    if media_totals["not_requested"]:
        flags.append("not_requested_media")
    if snapshot.diagnostics:
        flags.append("snapshot_diagnostics")
    if coverage.total_top_level == 0:
        status = "empty"
    elif flags:
        status = "partial"
    else:
        status = "good"
    return CoverageQuality(
        status=status,
        total_top_level=coverage.total_top_level,
        forward_child_count=coverage.forward_child_count,
        timezone=coverage.timezone,
        earliest_at=_iso(coverage.earliest_at),
        latest_at=_iso(coverage.latest_at),
        by_kind=dict(coverage.by_kind),
        media_by_kind=media_by_kind,
        media_totals=media_totals,
        media_coverage_ratio=ratio,
        dates_by_kind={
            kind: span.to_dict() for kind, span in sorted(coverage.dates_by_kind.items())
        },
        media_dates_by_kind={
            kind: span.to_dict() for kind, span in sorted(coverage.media_dates_by_kind.items())
        },
        flags=tuple(flags),
        snapshot_diagnostics=snapshot.diagnostics,
    )


def _run_view(record: RunRecord) -> RunView:
    stages = tuple(
        RunStageView(
            index=stage.index,
            analyzer_id=stage.analyzer_id,
            version=stage.version,
            status=stage.status,
            progress=stage.progress,
            progress_message=stage.progress_message,
            error_type=stage.error_type,
            diagnostics=stage.diagnostics,
        )
        for stage in record.stages
    )
    weights = [max(1, stage.estimated_workload) for stage in record.stages]
    if weights:
        progress = sum(
            weight * stage.progress for weight, stage in zip(weights, record.stages)
        ) / sum(weights)
    else:
        progress = 0.0
    if record.status in (RunStatus.succeeded, RunStatus.partial):
        progress = 1.0
    current = next(
        (stage.analyzer_id for stage in record.stages if stage.status is StageStatus.running),
        None,
    )
    if current is None:
        current = next(
            (stage.analyzer_id for stage in record.stages if stage.status is StageStatus.pending),
            None,
        )
    return RunView(
        run_id=record.run_id,
        snapshot_id=record.snapshot_id,
        group_id=record.group_id,
        status=record.status,
        progress=min(1.0, max(0.0, progress)),
        current_stage=current,
        can_cancel=record.status in (RunStatus.queued, RunStatus.running),
        stages=stages,
        coverage=record.coverage,
        diagnostics=record.diagnostics,
        created_at=_iso(record.created_at),
        started_at=_iso(record.started_at),
        finished_at=_iso(record.finished_at),
    )


class WorkflowService:
    """Group/range preview, consent and background run control for the GUI."""

    def __init__(
        self,
        source: ChatSourceAdapter,
        analysis_service: AnalysisService,
        *,
        preview_ttl_seconds: float = 300.0,
        max_previews: int = 2,
        clock: Callable[[], datetime] | None = None,
        decision_provider: DecisionProvider | None = None,
        generation_provider: GenerationProvider | None = None,
        embedding_provider: Any | None = None,
        decision_policy: DecisionPolicy | None = None,
        media_root: Path | str | None = None,
        utc_offset_minutes: int | None = None,
        redact_terms: Sequence[str] = (),
        max_snapshot_cache: int = 4,
        member_cache_ttl_seconds: float = _DEFAULT_MEMBER_CACHE_TTL_SECONDS,
        max_member_cache_entries: int = _DEFAULT_MAX_MEMBER_CACHE_ENTRIES,
    ) -> None:
        for name in ("list_groups", "build_snapshot"):
            if not callable(getattr(source, name, None)):
                raise TypeError("source must implement list_groups() and build_snapshot()")
        if not isinstance(analysis_service, AnalysisService):
            raise TypeError("analysis_service must be an AnalysisService")
        if (
            isinstance(preview_ttl_seconds, bool)
            or not isinstance(preview_ttl_seconds, (int, float))
            or not math.isfinite(float(preview_ttl_seconds))
            or preview_ttl_seconds <= 0
        ):
            raise ValueError("preview_ttl_seconds must be a positive finite number")
        max_previews = _bounded_int("max_previews", max_previews, 1, 32)
        max_snapshot_cache = _bounded_int("max_snapshot_cache", max_snapshot_cache, 1, 64)
        if (
            isinstance(member_cache_ttl_seconds, bool)
            or not isinstance(member_cache_ttl_seconds, (int, float))
            or not math.isfinite(float(member_cache_ttl_seconds))
            or not 0 <= float(member_cache_ttl_seconds) <= 3600
        ):
            raise ValueError(
                "member_cache_ttl_seconds must be a finite number between 0 and 3600"
            )
        max_member_cache_entries = _bounded_int(
            "max_member_cache_entries", max_member_cache_entries, 1, 256
        )
        if decision_provider is not None and (
            not callable(getattr(decision_provider, "capabilities", None))
            or not callable(getattr(decision_provider, "evaluate", None))
        ):
            raise TypeError("decision_provider must implement capabilities() and evaluate()")
        if generation_provider is not None and not callable(getattr(generation_provider, "generate", None)):
            raise TypeError("generation_provider must implement generate()")
        if embedding_provider is not None and not callable(getattr(embedding_provider, "embed", None)):
            raise TypeError("embedding_provider must implement embed()")
        if decision_policy is not None and not isinstance(decision_policy, DecisionPolicy):
            raise TypeError("decision_policy must be a DecisionPolicy or None")
        resolved_media_root: Path | None = None
        if media_root is not None:
            if not isinstance(media_root, (str, Path)):
                raise ValueError("media_root must be a path string, Path or None")
            text = str(media_root).strip()
            if not text:
                raise ValueError("media_root must not be empty")
            candidate = Path(text).expanduser()
            if not candidate.is_absolute():
                raise ValueError("media_root must be an absolute path")
            resolved_media_root = candidate.resolve()
        else:
            approved = getattr(source, "approved_root", None)
            if isinstance(approved, Path) and approved.is_absolute():
                resolved_media_root = approved.resolve()
        if utc_offset_minutes is not None and (
            isinstance(utc_offset_minutes, bool)
            or not isinstance(utc_offset_minutes, int)
            or not -720 <= utc_offset_minutes <= 840
        ):
            raise ValueError("utc_offset_minutes must be an integer between -720 and 840 or None")
        if isinstance(redact_terms, str) or not isinstance(redact_terms, Sequence):
            raise ValueError("redact_terms must be a sequence of strings")
        cleaned_terms: list[str] = []
        for term in redact_terms:
            if not isinstance(term, str):
                raise ValueError("redact_terms must contain strings")
            stripped = term.strip()
            if not 2 <= len(stripped) <= 64:
                raise ValueError("redact_terms entries must be 2..64 characters")
            if stripped not in cleaned_terms:
                cleaned_terms.append(stripped)
        if len(cleaned_terms) > 200:
            raise ValueError("redact_terms must contain at most 200 entries")

        self.source = source
        self.analysis_service = analysis_service
        self.preview_ttl_seconds = float(preview_ttl_seconds)
        self.max_previews = max_previews
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._decision_provider = decision_provider
        self._generation_provider = generation_provider
        self._embedding_provider = embedding_provider
        self._decision_policy = decision_policy
        self._media_root = resolved_media_root
        self._utc_offset_minutes = utc_offset_minutes
        self._redact_terms = tuple(cleaned_terms)
        self._max_snapshot_cache = max_snapshot_cache
        self._member_cache_ttl_seconds = float(member_cache_ttl_seconds)
        self._max_member_cache_entries = max_member_cache_entries
        self._lock = threading.RLock()
        self._previews: dict[str, _PreviewEntry] = {}
        self._run_snapshots: dict[str, Snapshot] = {}
        self._run_ai_requests: dict[str, tuple[str, ...]] = {}
        self._member_cache: dict[
            tuple[str, str | None, str | None],
            tuple[datetime, tuple[dict[str, Any], ...]],
        ] = {}
        self._group_names: dict[str, str] = {}
        self._report_cache: dict[tuple[Any, ...], AnalysisReport] = {}
        self._png_preview_cache: dict[tuple[Any, ...], RedactionPreview] = {}

    def _now(self) -> datetime:
        value = self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("workflow clock must return a timezone-aware datetime")
        return value.astimezone(timezone.utc)

    def list_groups(self) -> tuple[GroupOption, ...]:
        raw = self.source.list_groups()
        if not isinstance(raw, list):
            raise WorkflowError("source returned invalid groups")
        groups: list[GroupOption] = []
        for group in raw:
            if not isinstance(group, GroupInfo):
                raise WorkflowError("source returned an invalid group record")
            groups.append(GroupOption(
                source_id=group.source_id,
                account_scope=group.account_scope,
                group_id=group.group_id,
                display_name=group.display_name,
                message_count_hint=group.message_count_hint,
                last_active_at=group.last_active_at,
            ))
        result = tuple(
            sorted(
                groups,
                key=lambda item: (
                    item.last_active_at is None,
                    -(item.last_active_at or 0),
                    item.display_name.casefold(),
                    item.group_id,
                ),
            )
        )
        with self._lock:
            self._group_names = {item.group_id: item.display_name for item in result}
        return result

    def _available_ai_stages(self) -> tuple[str, ...]:
        available: list[str] = []
        if self._decision_provider is not None and getattr(self._decision_provider, "enabled", True) is True:
            available.append("jev")
        if self._generation_provider is not None and getattr(self._generation_provider, "enabled", True) is True:
            available.extend(("objective_roast", "topics"))
        if self._embedding_provider is not None and getattr(self._embedding_provider, "enabled", True) is True:
            available.append("embedding")
        return tuple(available)
    def _for_run_decision_provider(self) -> DecisionProvider | None:
        provider = self._decision_provider
        if provider is None:
            return None
        factory = getattr(provider, "with_fresh_budget", None)
        if callable(factory):
            if self._redact_terms:
                try:
                    return factory(redaction_terms=self._redact_terms)
                except TypeError:
                    return factory()
            return factory()
        return provider

    def _for_run_generation_provider(self) -> GenerationProvider | None:
        provider = self._generation_provider
        if provider is None:
            return None
        factory = getattr(provider, "with_fresh_budget", None)
        return factory() if callable(factory) else provider

    def _for_run_embedding_provider(self) -> Any | None:
        provider = self._embedding_provider
        if provider is None:
            return None
        with_terms = getattr(provider, "with_redaction_terms", None)
        if callable(with_terms):
            return with_terms(self._redact_terms)
        return provider


    def _consent_preview(self, snapshot: Snapshot, options: WorkflowOptions) -> ConsentPreview:
        available = self._available_ai_stages()
        available_set = set(available)
        unavailable = [stage for stage in options.ai_stages if stage not in available_set]
        active = [stage for stage in options.ai_stages if stage in available_set]

        warnings: list[str] = []
        if unavailable:
            warnings.append("requested_ai_stages_unavailable")

        data_categories = [
            "message_text",
            "sender_pseudonyms",
            "timestamps",
            "media_metadata",
            "link_titles",
        ]
        providers: list[str] = []
        remote_hosts: list[str] = []
        estimated_calls = 0
        estimated_tokens = 0
        message_count = len(snapshot.messages)

        if "jev" in active and self._decision_provider is not None:
            caps = self._decision_provider.capabilities()
            providers.append(f"{caps.provider_id}:{caps.model_id}")
            host = getattr(self._decision_provider, "endpoint_host", None)
            if isinstance(host, str) and host and host not in remote_hosts:
                remote_hosts.append(host)
            if "redacted_text_snippets" not in data_categories:
                data_categories.append("redacted_text_snippets")
            if message_count >= 2:
                decision_budget = getattr(self._decision_provider, "budget", None)
                max_jev_calls = getattr(decision_budget, "max_calls", None) or 200
                jev_calls = min(max_jev_calls, message_count)
                estimated_calls += jev_calls
                estimated_tokens += jev_calls * 300

        if ("objective_roast" in active or "topics" in active) and self._generation_provider is not None:
            gen_id = getattr(self._generation_provider, "provider_id", "generation")
            gen_model = getattr(self._generation_provider, "model_id", "unknown")
            providers.append(f"{gen_id}:{gen_model}")
            host = getattr(self._generation_provider, "endpoint_host", None)
            if isinstance(host, str) and host and host not in remote_hosts:
                remote_hosts.append(host)
            if "redacted_dialogue_chunks" not in data_categories:
                data_categories.append("redacted_dialogue_chunks")
            if "computed_metrics" not in data_categories:
                data_categories.append("computed_metrics")
            if message_count > 0:
                if "objective_roast" in active:
                    chunks = min(20, max(1, (message_count + 19) // 20))
                    estimated_calls += chunks + 2
                    estimated_tokens += chunks * 1200 + 2400
                if "topics" in active:
                    t_chunks = min(12, max(1, (message_count + 19) // 20))
                    estimated_calls += t_chunks
                    estimated_tokens += t_chunks * 1200


        if "embedding" in active and self._embedding_provider is not None:
            emb_id = getattr(self._embedding_provider, "provider_id", "embedding")
            emb_model = getattr(self._embedding_provider, "model_id", "unknown")
            providers.append(f"{emb_id}:{emb_model}")
            host = getattr(self._embedding_provider, "endpoint_host", None)
            if isinstance(host, str) and host and host not in remote_hosts:
                remote_hosts.append(host)
            if "redacted_text_snippets" not in data_categories:
                data_categories.append("redacted_text_snippets")
            if message_count > 0:
                estimated_calls += max(1, math.ceil(min(message_count, 1000) / 64))
                estimated_tokens += min(message_count, 1000) * 150
        network_required = bool(remote_hosts)
        if network_required:
            warnings.append("pseudonymization_is_not_anonymization")
        destination = ", ".join(remote_hosts) if remote_hosts else "local_device"

        return ConsentPreview(
            required=True,
            destination=destination,
            network_required=network_required,
            data_categories=tuple(data_categories),
            providers=tuple(dict.fromkeys(providers)),
            requested_ai_stages=options.ai_stages,
            available_ai_stages=available,
            estimated_calls=estimated_calls,
            estimated_input_tokens=estimated_tokens,
            warnings=tuple(warnings),
        )

    def preview(
        self,
        group_id: str,
        time_range: TimeRange | None = None,
        options: WorkflowOptions | None = None,
    ) -> WorkflowPreview:
        if not isinstance(group_id, str) or not group_id:
            raise WorkflowError("group_id must be a non-empty string")
        if time_range is not None and not isinstance(time_range, TimeRange):
            raise TypeError("time_range must be a TimeRange or None")
        options = options or WorkflowOptions()
        if not isinstance(options, WorkflowOptions):
            raise TypeError("options must be WorkflowOptions or None")
        group = next((item for item in self.list_groups() if item.group_id == group_id), None)
        if group is None:
            raise WorkflowError("unknown group")
        snapshot = self.source.build_snapshot(group_id, time_range)
        if not isinstance(snapshot, Snapshot):
            raise WorkflowError("source returned an invalid snapshot")
        if snapshot.group_id != group_id:
            raise WorkflowError("snapshot group does not match the requested group")
        now = self._now()
        expires_at = now + timedelta(seconds=self.preview_ttl_seconds)
        preview_id = uuid.uuid4().hex
        preview = WorkflowPreview(
            preview_id=preview_id,
            group=group,
            time_range=snapshot.time_range,
            snapshot_id=snapshot.snapshot_id,
            coverage=_coverage_quality(snapshot),
            consent=self._consent_preview(snapshot, options),
            created_at=_iso(now) or "",
            expires_at=_iso(expires_at) or "",
        )
        entry = _PreviewEntry(
            snapshot=snapshot,
            options=options,
            preview=preview,
            expires_at=expires_at,
        )
        with self._lock:
            self._purge_expired(now)
            if len(self._previews) >= self.max_previews:
                oldest = min(self._previews, key=lambda key: self._previews[key].preview.created_at)
                self._previews.pop(oldest, None)
            self._previews[preview_id] = entry
        return preview

    def _purge_expired(self, now: datetime) -> None:
        expired = [key for key, entry in self._previews.items() if now >= entry.expires_at]
        for key in expired:
            self._previews.pop(key, None)

    def _get_preview(self, preview_id: str) -> _PreviewEntry:
        with self._lock:
            entry = self._previews.get(preview_id)
            if entry is None:
                raise WorkflowPreviewExpired("preview is missing or expired")
            if self._now() >= entry.expires_at:
                self._previews.pop(preview_id, None)
                raise WorkflowPreviewExpired("preview is missing or expired")
            return entry

    def preview_period(
        self,
        group_id: str,
        period: ReportPeriod,
        options: WorkflowOptions | None = None,
    ) -> PeriodPreview:
        """Preview an explicitly selected historical period; no scheduler runs."""
        if not isinstance(period, ReportPeriod):
            raise TypeError("period must be a ReportPeriod")
        preview = self.preview(group_id, period.time_range(), options)
        return PeriodPreview(period, preview)

    def start(
        self,
        preview_id: str,
        *,
        options: WorkflowOptions | None = None,
    ) -> str:
        entry = self._get_preview(preview_id)
        selected = options or entry.options
        if not isinstance(selected, WorkflowOptions):
            raise TypeError("options must be WorkflowOptions or None")
        if not selected.consent:
            raise WorkflowConsentRequired("explicit consent is required before analysis")
        if (
            selected.include_forward_children != entry.options.include_forward_children
            or selected.ai_stages != entry.options.ai_stages
            or selected.focus_senders != entry.options.focus_senders
        ):
            raise WorkflowConsentRequired(
                "options changed after preview; create a new preview before starting"
            )
        available = set(self._available_ai_stages())
        unavailable = [stage for stage in selected.ai_stages if stage not in available]
        if unavailable:
            raise WorkflowUnavailable("requested AI stages are not available in this build")

        config: dict[str, Any] = {
            "include_forward_children": selected.include_forward_children,
        }
        if self._media_root is not None:
            config["media_root"] = str(self._media_root)
        if self._utc_offset_minutes is not None:
            config["utc_offset_minutes"] = self._utc_offset_minutes
        if self._redact_terms:
            config["redact_terms"] = list(self._redact_terms)

        extra_analyzers: list[Analyzer] = []
        override_analyzers: list[Analyzer] = []
        providers_used: list[str] = []
        models_used: list[str] = []
        run_decision = self._for_run_decision_provider()
        run_generation = self._for_run_generation_provider()
        run_embedding = self._for_run_embedding_provider()
        if "jev" in selected.ai_stages and run_decision is not None:
            extra_analyzers.append(
                SemanticDecisionAnalyzer(
                    run_decision,
                    policy=self._decision_policy,
                )
            )
            caps = run_decision.capabilities()
            providers_used.append(caps.provider_id)
            models_used.append(caps.model_id)
        if "objective_roast" in selected.ai_stages and run_generation is not None:
            extra_analyzers.append(SummaryAnalyzer(run_generation))
            providers_used.append(getattr(run_generation, "provider_id", "generation"))
            models_used.append(getattr(run_generation, "model_id", "unknown"))
        if "topics" in selected.ai_stages and run_generation is not None:
            extra_analyzers.append(TopicAnalyzer(run_generation))
            providers_used.append(getattr(run_generation, "provider_id", "generation"))
            models_used.append(getattr(run_generation, "model_id", "unknown"))
        if "embedding" in selected.ai_stages and run_embedding is not None:
            override_analyzers.append(EmbeddingRetrievalAnalyzer(provider=run_embedding))
            providers_used.append(getattr(run_embedding, "provider_id", "embedding"))
            models_used.append(getattr(run_embedding, "model_id", "unknown"))
        context = AnalysisContext(
            config_version="cl-12-gui-v1",
            config=config,
            provider=", ".join(dict.fromkeys(providers_used)) or None,
            model_id=", ".join(dict.fromkeys(models_used)) or None,
        )
        run_id = self.analysis_service.submit(
            entry.snapshot,
            context,
            extra_analyzers=extra_analyzers,
            override_analyzers=override_analyzers,
        )
        if selected.focus_senders:
            self._write_focus_senders(run_id, selected.focus_senders)
        with self._lock:
            self._previews.pop(preview_id, None)
            self._cache_run_snapshot(run_id, entry.snapshot, selected.ai_stages)
        return run_id

    def _cache_run_snapshot(
        self,
        run_id: str,
        snapshot: Snapshot,
        ai_stages: tuple[str, ...],
    ) -> None:
        self._run_snapshots.pop(run_id, None)
        self._run_snapshots[run_id] = snapshot
        self._run_ai_requests.pop(run_id, None)
        self._run_ai_requests[run_id] = ai_stages
        while len(self._run_snapshots) > self._max_snapshot_cache:
            oldest = next(iter(self._run_snapshots))
            self._run_snapshots.pop(oldest, None)
            self._run_ai_requests.pop(oldest, None)
        while len(self._run_ai_requests) > self._max_snapshot_cache:
            oldest = next(iter(self._run_ai_requests))
            self._run_ai_requests.pop(oldest, None)

    def _resolve_snapshot(self, record: RunRecord, *, rebuild: bool = False) -> Snapshot | None:
        with self._lock:
            cached = self._run_snapshots.get(record.run_id)
        if cached is not None:
            if cached.snapshot_id == record.snapshot_id:
                return cached
        if not rebuild:
            return None
        rebuilt = self.source.build_snapshot(record.group_id, record.time_range)
        if not isinstance(rebuilt, Snapshot) or rebuilt.snapshot_id != record.snapshot_id:
            raise WorkflowError("snapshot no longer matches the recorded run")
        with self._lock:
            self._cache_run_snapshot(
                record.run_id,
                rebuilt,
                self._run_ai_requests.get(record.run_id, ()),
            )
        return rebuilt

    def _quote_selection_path(self, run_id: str) -> Path:
        return self.analysis_service.run_workspace(run_id) / _QUOTE_SELECTION_FILE

    def _banter_cache_path(self, run_id: str) -> Path:
        return self.analysis_service.run_workspace(run_id) / _BANTER_CACHE_FILE

    def _focus_senders_path(self, run_id: str) -> Path:
        return self.analysis_service.run_workspace(run_id) / _FOCUS_SENDERS_FILE

    def _read_focus_senders(self, run_id: str) -> tuple[str, ...]:
        try:
            payload = json.loads(self._focus_senders_path(run_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ()
        items = payload.get("focus_senders") if isinstance(payload, Mapping) else None
        if items is None:
            return ()
        try:
            return _normalize_focus_senders(items, error_cls=WorkflowError)
        except WorkflowError:
            return ()

    def _write_focus_senders(self, run_id: str, focus_senders: Sequence[str]) -> None:
        path = self._focus_senders_path(run_id)
        cleaned = _normalize_focus_senders(focus_senders, error_cls=WorkflowError)
        if not cleaned:
            path.unlink(missing_ok=True)
            self._member_focus_cache_path(run_id).unlink(missing_ok=True)
            return
        ensure_private_directory(path.parent, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(
            json.dumps(
                {"version": 1, "focus_senders": list(cleaned)},
                ensure_ascii=False,
                allow_nan=False,
            ),
            encoding="utf-8",
        )
        ensure_private_file(temporary)
        os.replace(temporary, path)
        ensure_private_file(path)

    def _member_focus_cache_path(self, run_id: str) -> Path:
        return self.analysis_service.run_workspace(run_id) / _MEMBER_FOCUS_CACHE_FILE

    def _read_member_focus_cache(
        self,
        record: RunRecord,
        focus_senders: Sequence[str],
    ) -> dict[str, Any] | None:
        try:
            payload = json.loads(
                self._member_focus_cache_path(record.run_id).read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return None
        if not isinstance(payload, Mapping):
            return None
        expected_senders = list(focus_senders)
        if (
            payload.get("version") != _MEMBER_FOCUS_CACHE_VERSION
            or payload.get("snapshot_id") != record.snapshot_id
            or payload.get("report_version") != REPORT_VERSION
            or payload.get("focus_senders") != expected_senders
        ):
            return None
        member_focus = payload.get("member_focus")
        if not isinstance(member_focus, Mapping):
            return None
        if member_focus.get("selected_senders") != expected_senders:
            return None
        return dict(member_focus)

    def _write_member_focus_cache(
        self,
        record: RunRecord,
        focus_senders: Sequence[str],
        member_focus: Mapping[str, Any],
    ) -> None:
        cleaned = _normalize_focus_senders(focus_senders, error_cls=WorkflowError)
        if not cleaned:
            return
        path = self._member_focus_cache_path(record.run_id)
        temporary = path.with_name(path.name + ".tmp")
        try:
            encoded = json.dumps(
                {
                    "version": _MEMBER_FOCUS_CACHE_VERSION,
                    "snapshot_id": record.snapshot_id,
                    "report_version": REPORT_VERSION,
                    "focus_senders": list(cleaned),
                    "member_focus": dict(member_focus),
                },
                ensure_ascii=False,
                allow_nan=False,
            )
            ensure_private_directory(path.parent, exist_ok=True)
            temporary.write_text(encoded, encoding="utf-8")
            ensure_private_file(temporary)
            os.replace(temporary, path)
            ensure_private_file(path)
        except (OSError, TypeError, ValueError):
            temporary.unlink(missing_ok=True)

    def _read_banter_cache(self, run_id: str) -> dict[str, Any]:
        default: dict[str, Any] = {"active_key": None, "entries": {}}
        try:
            payload = json.loads(self._banter_cache_path(run_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default
        if not isinstance(payload, Mapping):
            return default
        entries_raw = payload.get("entries")
        entries: dict[str, dict[str, Any]] = {}
        if isinstance(entries_raw, Mapping):
            for key, item in entries_raw.items():
                if isinstance(key, str) and isinstance(item, Mapping) and isinstance(item.get("text"), str):
                    entries[key] = dict(item)
        active = payload.get("active_key")
        return {
            "active_key": active if isinstance(active, str) and active in entries else None,
            "entries": entries,
        }

    def _write_banter_cache(self, run_id: str, cache: Mapping[str, Any]) -> None:
        path = self._banter_cache_path(run_id)
        ensure_private_directory(path.parent, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(
            json.dumps(
                {
                    "version": 1,
                    "active_key": cache.get("active_key"),
                    "entries": dict(cache.get("entries") or {}),
                },
                ensure_ascii=False,
                allow_nan=False,
            ),
            encoding="utf-8",
        )
        ensure_private_file(temporary)
        os.replace(temporary, path)
        ensure_private_file(path)

    def _read_quote_selection(self, run_id: str) -> tuple[SourceQuote, ...]:
        try:
            payload = json.loads(self._quote_selection_path(run_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ()
        items = payload.get("quotes") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            return ()
        quotes: list[SourceQuote] = []
        for item in items[:50]:
            if not isinstance(item, Mapping):
                continue
            try:
                quotes.append(SourceQuote(**dict(item)))
            except (TypeError, ValueError):
                continue
        return tuple(quotes)

    def _write_quote_selection(self, run_id: str, quotes: Sequence[SourceQuote]) -> None:
        path = self._quote_selection_path(run_id)
        if not quotes:
            path.unlink(missing_ok=True)
            return
        ensure_private_directory(path.parent, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(
            json.dumps(
                {"version": 1, "quotes": [quote.to_dict() for quote in quotes]},
                ensure_ascii=False,
                allow_nan=False,
            ),
            encoding="utf-8",
        )
        ensure_private_file(temporary)
        os.replace(temporary, path)
        ensure_private_file(path)

    def quote_candidates(self, run_id: str, limit: int = 30) -> tuple[SourceQuote, ...]:
        limit = _bounded_int("limit", limit, 1, 50)
        record = self.analysis_service.get(run_id)
        if record is None:
            raise WorkflowRunNotFound("unknown analysis run")
        snapshot = self._resolve_snapshot(record, rebuild=True)
        if snapshot is None:
            raise WorkflowError("snapshot no longer matches the recorded run")
        return select_source_quotes(
            snapshot,
            _text_evidence_ids(snapshot, min(200, max(limit * 4, 40))),
            max_quotes=limit,
        )

    def selected_quotes(self, run_id: str) -> tuple[SourceQuote, ...]:
        if self.analysis_service.get(run_id) is None:
            raise WorkflowRunNotFound("unknown analysis run")
        return self._read_quote_selection(run_id)

    def save_quotes(self, run_id: str, evidence_ids: Sequence[str]) -> tuple[SourceQuote, ...]:
        if isinstance(evidence_ids, (str, bytes)) or not isinstance(evidence_ids, Sequence):
            raise WorkflowError("evidence_ids must be a sequence of strings")
        ordered: list[str] = []
        seen: set[str] = set()
        for evidence_id in evidence_ids:
            if not isinstance(evidence_id, str) or not evidence_id:
                raise WorkflowError("evidence_ids must contain non-empty strings")
            if evidence_id not in seen:
                seen.add(evidence_id)
                ordered.append(evidence_id)
        if len(ordered) > 50:
            raise WorkflowError("at most 50 quotes can be selected")
        record = self.analysis_service.get(run_id)
        if record is None:
            raise WorkflowRunNotFound("unknown analysis run")
        snapshot = self._resolve_snapshot(record, rebuild=True)
        if snapshot is None:
            raise WorkflowError("snapshot no longer matches the recorded run")
        quotes = select_source_quotes(snapshot, ordered, max_quotes=len(ordered))
        if len(quotes) != len(ordered):
            raise WorkflowError(
                "selected quotes must be unique, non-placeholder text evidence"
            )
        self._write_quote_selection(run_id, quotes)
        self._invalidate_png_preview(run_id)
        return quotes

    def list_group_members(
        self,
        group_id: str,
        time_range: TimeRange | None = None,
    ) -> list[dict[str, Any]]:
        """List local group members, reusing a short-lived per-range cache.

        The cache absorbs duplicate GUI requests; its TTL bounds how long newly
        arrived messages can remain invisible. Set ``member_cache_ttl_seconds=0``
        to disable it.
        """
        if not isinstance(group_id, str) or not group_id:
            raise WorkflowError("group_id must be a non-empty string")
        if time_range is not None and not isinstance(time_range, TimeRange):
            raise TypeError("time_range must be TimeRange or None")

        cache_key = (
            group_id,
            time_range.start.isoformat() if time_range is not None and time_range.start else None,
            time_range.end.isoformat() if time_range is not None and time_range.end else None,
        )
        cached = self._get_cached_members(cache_key)
        if cached is not None:
            return cached

        adapter_method = getattr(self.source, "list_group_members", None)
        if callable(adapter_method):
            try:
                raw_members = adapter_method(group_id, time_range=time_range)
            except KeyError as error:
                raise WorkflowError("unknown group") from error
            if not isinstance(raw_members, list):
                raise WorkflowError("source returned invalid group members")
            members = [dict(item) for item in raw_members if isinstance(item, Mapping)]
        else:
            group = next((item for item in self.list_groups() if item.group_id == group_id), None)
            if group is None:
                raise WorkflowError("unknown group")
            snapshot = self.source.build_snapshot(group_id, time_range)
            if not isinstance(snapshot, Snapshot):
                raise WorkflowError("source returned an invalid snapshot")
            counts: dict[str, int] = {}
            latest: dict[str, int] = {}
            for msg in snapshot.messages:
                sender = msg.sender_pseudonym
                if not sender or sender == "system":
                    continue
                counts[sender] = counts.get(sender, 0) + 1
                ts = int(msg.sent_at.timestamp())
                if ts > latest.get(sender, 0):
                    latest[sender] = ts
            members = [
                {
                    "sender_pseudonym": sender,
                    "display_name": sender,
                    "message_count": count,
                    "last_active_at": latest[sender] if latest.get(sender, 0) > 0 else None,
                }
                for sender, count in counts.items()
            ]
            members.sort(
                key=lambda item: (
                    -item["message_count"],
                    -(item["last_active_at"] or 0),
                    item["display_name"].casefold(),
                    item["sender_pseudonym"],
                )
            )

        self._store_cached_members(cache_key, members)
        return members

    def _get_cached_members(
        self,
        cache_key: tuple[str, str | None, str | None],
    ) -> list[dict[str, Any]] | None:
        if self._member_cache_ttl_seconds <= 0:
            return None
        now = self._now()
        with self._lock:
            cached = self._member_cache.pop(cache_key, None)
            if cached is None:
                return None
            stored_at, members = cached
            age = (now - stored_at).total_seconds()
            if 0 <= age < self._member_cache_ttl_seconds:
                self._member_cache[cache_key] = cached
                return [dict(item) for item in members]
        return None

    def _store_cached_members(
        self,
        cache_key: tuple[str, str | None, str | None],
        members: Sequence[Mapping[str, Any]],
    ) -> None:
        if self._member_cache_ttl_seconds <= 0:
            return
        stored_at = self._now()
        with self._lock:
            self._member_cache.pop(cache_key, None)
            self._member_cache[cache_key] = (
                stored_at,
                tuple(dict(item) for item in members),
            )
            while len(self._member_cache) > self._max_member_cache_entries:
                self._member_cache.pop(next(iter(self._member_cache)))

    @staticmethod
    def _file_signature(path: Path) -> tuple[int, int] | None:
        try:
            stat = path.stat()
        except OSError:
            return None
        return stat.st_mtime_ns, stat.st_size

    def set_member_focus(
        self,
        run_id: str,
        focus_senders: Sequence[str],
    ) -> dict[str, Any]:
        cleaned = _normalize_focus_senders(focus_senders, error_cls=WorkflowError)
        record = self.analysis_service.get(run_id)
        if record is None:
            raise WorkflowRunNotFound("unknown analysis run")
        if cleaned:
            snapshot = self._resolve_snapshot(record, rebuild=True)
            if snapshot is None:
                raise WorkflowError("snapshot no longer matches the recorded run")
        self._write_focus_senders(run_id, cleaned)
        self._invalidate_png_preview(run_id)
        report_dict = self.report(run_id).to_dict()
        return {
            "run_id": run_id,
            "focus_senders": list(cleaned),
            "member_focus": report_dict.get("member_focus"),
        }

    def report(self, run_id: str) -> AnalysisReport:
        record = self.analysis_service.get(run_id)
        if record is None:
            raise WorkflowRunNotFound("unknown analysis run")
        snapshot = self._resolve_snapshot(record, rebuild=False)
        focus_senders = self._read_focus_senders(run_id)
        cached_member_focus: dict[str, Any] | None = None
        extra_limitations: list[str] = []
        if focus_senders and snapshot is None:
            cached_member_focus = self._read_member_focus_cache(record, focus_senders)
            if cached_member_focus is None:
                try:
                    snapshot = self._resolve_snapshot(record, rebuild=True)
                except (WorkflowError, KeyError):
                    snapshot = None
                if snapshot is None:
                    extra_limitations.append("member_focus_unavailable:snapshot_unavailable")
        cache_key = (
            run_id,
            record.snapshot_id,
            record.status.value,
            tuple(_stage_cache_fingerprint(stage) for stage in record.stages),
            snapshot is not None,
            focus_senders,
            self._file_signature(self._quote_selection_path(run_id)),
            self._file_signature(self._banter_cache_path(run_id)),
            REPORT_VERSION,
        )
        with self._lock:
            cached_report = self._report_cache.get(cache_key)
            has_group_name = record.group_id in self._group_names
            cached_group_name = self._group_names.get(record.group_id)
        if cached_report is not None and has_group_name:
            if cached_group_name != cached_report.group_name:
                cached_report = replace(cached_report, group_name=cached_group_name)
            return cached_report
        group_name: str | None = None
        try:
            group = next((item for item in self.list_groups() if item.group_id == record.group_id), None)
            if group is not None:
                group_name = group.display_name
        except WorkflowError:
            group_name = cached_group_name if has_group_name else None
        if cached_report is not None:
            if cached_report.group_name != group_name:
                cached_report = replace(cached_report, group_name=group_name)
            return cached_report
        present_stages = {stage.analyzer_id for stage in record.stages}
        disabled_ai = tuple(
            stage_name
            for stage_name, analyzer_id in _AI_STAGE_ANALYZER_IDS.items()
            if analyzer_id not in present_stages
        )
        report = ReportComposer().compose(
            record,
            snapshot=snapshot,
            group_name=group_name,
            disabled_ai_stages=disabled_ai,
            focus_senders=() if cached_member_focus is not None else focus_senders,
            extra_limitations=tuple(extra_limitations),
        )
        if cached_member_focus is not None:
            report = replace(report, member_focus=cached_member_focus)
        elif focus_senders and report.member_focus is not None:
            self._write_member_focus_cache(record, focus_senders, report.member_focus)
        selected = self._read_quote_selection(run_id)
        if selected:
            report = replace(
                report,
                selected_quotes=tuple(quote.to_dict() for quote in selected),
            )
        banter_cache = self._read_banter_cache(run_id)
        if report.banter is not None and (banter_cache["entries"] or banter_cache["active_key"]):
            merged_banter = dict(report.banter)
            merged_entries = {
                key: dict(val)
                for key, val in (merged_banter.get("entries") or {}).items()
                if isinstance(val, Mapping)
            }
            merged_entries.update(banter_cache["entries"])
            active_key = banter_cache["active_key"]
            if not isinstance(active_key, str) or active_key not in merged_entries:
                active_key = merged_banter.get("active_key")
            merged_banter["entries"] = merged_entries
            merged_banter["active_key"] = active_key
            report = replace(report, banter=merged_banter)
        if record.status.is_terminal and not extra_limitations:
            with self._lock:
                self._report_cache.pop(cache_key, None)
                self._report_cache[cache_key] = report
                while len(self._report_cache) > _MAX_REPORT_CACHE:
                    self._report_cache.pop(next(iter(self._report_cache)))
        return report

    def generate_banter(
        self,
        run_id: str,
        *,
        style: str = "playful",
        target_sender: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Generate or reuse grounded multi-style banter for a completed run."""
        if not isinstance(style, str) or style not in BANTER_STYLES:
            raise WorkflowError(f"unsupported banter style: {style}")
        if target_sender is not None and (not isinstance(target_sender, str) or not target_sender.strip()):
            raise WorkflowError("target_sender must be a non-empty string or None")
        if not isinstance(force, bool):
            raise WorkflowError("force must be a boolean")
        target = target_sender.strip() if target_sender is not None else None

        record = self.analysis_service.get(run_id)
        if record is None:
            raise WorkflowRunNotFound("unknown analysis run")
        if record.status not in (RunStatus.succeeded, RunStatus.partial):
            raise WorkflowError("banter requires a completed or partial analysis run")

        report_obj = self.report(run_id)
        report_dict = report_obj.to_dict()
        repeater_item: Mapping[str, Any] | None = None
        if target is not None:
            repeater_item = next(
                (item for item in report_dict.get("repeaters", ()) if item.get("sender_pseudonym") == target),
                None,
            )
            if repeater_item is None:
                raise WorkflowError("target_sender is not a repeater in this run")

        target_key = f"member:{target}" if target is not None else "group"
        entry_key = f"{target_key}:{style}"
        expected_hash = banter_prompt_hash(style)
        cache = self._read_banter_cache(run_id)

        if not force:
            cached_entry = cache["entries"].get(entry_key)
            if isinstance(cached_entry, Mapping) and cached_entry.get("prompt_hash") == expected_hash:
                if cache.get("active_key") != entry_key:
                    cache["active_key"] = entry_key
                    self._write_banter_cache(run_id, cache)
                    self._invalidate_png_preview(run_id)
                return {
                    "run_id": run_id,
                    "cached": True,
                    "entry": dict(cached_entry),
                    "banter": self.report(run_id).to_dict()["banter"],
                }
            seeded = ((report_dict.get("banter") or {}).get("entries") or {}).get(entry_key)
            if entry_key == "group:playful" and isinstance(seeded, Mapping) and str(seeded.get("text") or "").strip():
                cache["entries"][entry_key] = dict(seeded)
                cache["active_key"] = entry_key
                self._write_banter_cache(run_id, cache)
                self._invalidate_png_preview(run_id)
                return {
                    "run_id": run_id,
                    "cached": True,
                    "entry": dict(seeded),
                    "banter": self.report(run_id).to_dict()["banter"],
                }

        if self._generation_provider is None or getattr(self._generation_provider, "enabled", True) is not True:
            raise WorkflowUnavailable("generation provider is not configured")

        stage_outputs = {
            stage.analyzer_id: stage.output
            for stage in record.stages
            if stage.status is StageStatus.succeeded
        }
        facts = build_facts_from_records(
            record.coverage,
            time_range_start=record.time_range.start.isoformat() if record.time_range.start else None,
            time_range_end=record.time_range.end.isoformat() if record.time_range.end else None,
            timezone_name=record.timezone,
            total_messages=int(record.coverage.get("total_top_level", 0)),
            analyzer_outputs=stage_outputs,
        )
        narrative = report_dict.get("narrative") or {}
        topics_data = report_dict.get("topics") or {}
        repetition = report_dict.get("repetition") or {}
        facts_list = list(facts)
        next_idx = len(facts_list) + 1
        seen_labels = {str(item.get("label") or "") for item in facts_list}
        overall_rep = repetition.get("overall") if isinstance(repetition.get("overall"), Mapping) else {}
        for key in ("eligible_messages", "analyzed_messages", "confirmed_duplicate_messages"):
            val = overall_rep.get(key)
            label = f"repetition.overall.{key}"
            if isinstance(val, int) and not isinstance(val, bool) and label not in seen_labels:
                facts_list.append({"id": f"F{next_idx}", "label": label, "value": val, "text": f"{label} = {val}"})
                seen_labels.add(label)
                next_idx += 1
        sep_counts = repetition.get("separate_counts") if isinstance(repetition.get("separate_counts"), Mapping) else {}
        for key, val in sorted(sep_counts.items()):
            label = f"repetition.separate_counts.{key}"
            if isinstance(val, int) and not isinstance(val, bool) and label not in seen_labels:
                facts_list.append({"id": f"F{next_idx}", "label": label, "value": val, "text": f"{label} = {val}"})
                seen_labels.add(label)
                next_idx += 1

        raw_objective = str(narrative.get("objective") or "")
        objective_clean = (
            redact_text(raw_objective, max_chars=2000, terms=self._redact_terms)
            if raw_objective
            else ""
        )
        topic_labels = [
            redact_text(str(item.get("label")), max_chars=120, terms=self._redact_terms)
            for item in (topics_data.get("topics") or narrative.get("topics") or ())
            if isinstance(item, Mapping) and str(item.get("label") or "").strip()
        ][:8]
        if target is not None and repeater_item is not None:
            context_payload: dict[str, Any] = {
                "repeater": {
                    "rank": repeater_item.get("rank"),
                    "sender_pseudonym": repeater_item.get("sender_pseudonym"),
                    "repeat_count": repeater_item.get("repeat_count"),
                    "total_messages": repeater_item.get("total_messages"),
                    "by_kind": repeater_item.get("by_kind"),
                    "short_phrase_repeats": repeater_item.get("short_phrase_repeats"),
                },
                "objective": objective_clean,
                "topic_labels": topic_labels,
            }
        else:
            context_payload = {
                "overall_repetition": repetition.get("overall", {}),
                "separate_counts": repetition.get("separate_counts", {}),
                "objective": objective_clean,
                "topic_labels": topic_labels,
                "top_repeaters": [
                    {
                        "rank": item.get("rank"),
                        "repeat_count": item.get("repeat_count"),
                        "by_kind": item.get("by_kind"),
                    }
                    for item in report_dict.get("repeaters", ())[:3]
                ],
            }

        run_generation = self._for_run_generation_provider() or self._generation_provider
        try:
            entry = SummaryComposer(run_generation).render_banter(
                facts_list,
                context_payload,
                style=style,
                target_sender=target,
            )
        except (SummaryError, GenerationError) as error:
            raise WorkflowError(str(error)) from error

        cache["entries"][entry_key] = entry
        cache["active_key"] = entry_key
        self._write_banter_cache(run_id, cache)
        self._invalidate_png_preview(run_id)
        return {
            "run_id": run_id,
            "cached": False,
            "entry": entry,
            "banter": self.report(run_id).to_dict()["banter"],
        }

    def evidence(
        self,
        run_id: str,
        evidence_ids: Sequence[str],
        *,
        context_window: int = 2,
        redact: bool = False,
        max_items: int = 100,
    ) -> tuple[EvidenceRecord, ...]:
        record = self.analysis_service.get(run_id)
        if record is None:
            raise WorkflowRunNotFound("unknown analysis run")
        snapshot = self._resolve_snapshot(record, rebuild=True)
        assert snapshot is not None
        return lookup_evidence(
            snapshot,
            evidence_ids,
            context_window=context_window,
            redact=redact,
            redact_terms=self._redact_terms,
            max_items=max_items,
        )

    @staticmethod
    def _first_readable_image_ref(
        media_refs: Sequence[MediaRef],
        *,
        owner_kind: str,
    ) -> MediaRef | None:
        for ref in media_refs:
            if ref.role is MediaRole.thumbnail:
                continue
            if ref.status is not MediaStatus.readable or not ref.relative_path:
                continue
            if ref.kind in _MEDIA_PREVIEW_IMAGE_KINDS or (
                owner_kind in _MEDIA_PREVIEW_IMAGE_KINDS
                and ref.role is MediaRole.main
                and (ref.mime or "").lower().startswith("image/")
            ):
                return ref
        return None

    @classmethod
    def _find_evidence_media_ref(
        cls,
        snapshot: Snapshot,
        evidence_id: str,
    ) -> MediaRef | None:
        for message in snapshot.messages:
            if message.message_id == evidence_id:
                return cls._first_readable_image_ref(
                    message.media_refs,
                    owner_kind=message.kind,
                )
            stack = list(message.forward_children)
            while stack:
                child = stack.pop()
                if child.child_id == evidence_id:
                    return cls._first_readable_image_ref(
                        child.media_refs,
                        owner_kind=child.kind,
                    )
                if child.forward_children:
                    stack.extend(child.forward_children)
        return None

    def _resolved_media_root(self) -> Path | None:
        if self._media_root is not None:
            return self._media_root
        approved = getattr(self.source, "approved_root", None)
        if isinstance(approved, Path) and approved.is_absolute():
            return approved.resolve()
        return None

    def media_preview(
        self,
        run_id: str,
        evidence_id: str,
        *,
        max_dim: int = 256,
    ) -> dict[str, Any]:
        if not isinstance(run_id, str) or not run_id:
            raise WorkflowError("run_id must be a non-empty string")
        if not isinstance(evidence_id, str) or not evidence_id:
            raise WorkflowError("evidence_id must be a non-empty string")
        max_dim = _bounded_int("max_dim", max_dim, 32, 1024)
        record = self.analysis_service.get(run_id)
        if record is None:
            raise WorkflowRunNotFound("unknown analysis run")

        def _unavailable(reason: str) -> dict[str, Any]:
            return {
                "run_id": run_id,
                "evidence_id": evidence_id,
                "available": False,
                "data_url": None,
                "mime": None,
                "width": None,
                "height": None,
                "reason": reason,
            }

        media_root = self._resolved_media_root()
        if media_root is None:
            return _unavailable("media_root_unavailable")

        snapshot = self._resolve_snapshot(record, rebuild=False)
        if snapshot is None:
            try:
                snapshot = self._resolve_snapshot(record, rebuild=True)
            except (WorkflowError, KeyError):
                snapshot = None
        if snapshot is None:
            return _unavailable("media_unavailable")

        ref = self._find_evidence_media_ref(snapshot, evidence_id)
        if ref is None or not ref.relative_path:
            return _unavailable("media_unavailable")

        target = resolve_safe_path(media_root, ref.relative_path)
        if target is None:
            return _unavailable("media_unavailable")
        try:
            if not target.is_file() or target.stat().st_size > MAX_MEDIA_FILE_BYTES:
                return _unavailable("media_unavailable")
        except OSError:
            return _unavailable("media_unavailable")

        try:
            with Image.open(target, formats=tuple(sorted(SUPPORTED_IMAGE_FORMATS))) as opened:
                if (opened.format or "").upper() not in SUPPORTED_IMAGE_FORMATS:
                    return _unavailable("media_unavailable")
                width, height = opened.size
                if width <= 0 or height <= 0 or width * height > MAX_IMAGE_TOTAL_PIXELS:
                    return _unavailable("media_unavailable")
                n_frames = int(getattr(opened, "n_frames", 1))
                if n_frames > 1:
                    opened.seek(0)
                    opened.load()
                    frame = opened.copy()
                else:
                    frame = ImageOps.exif_transpose(opened)
                    if frame is None:
                        frame = opened.copy()
                target_mode = (
                    "RGBA"
                    if frame.mode in ("RGBA", "LA")
                    or (frame.mode == "P" and "transparency" in frame.info)
                    else "RGB"
                )
                converted = frame if frame.mode == target_mode else frame.convert(target_mode)
                if frame is not opened and converted is not frame:
                    frame.close()
                if converted is opened:
                    converted = opened.copy()
                try:
                    converted.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
                    out_w, out_h = converted.size
                    buf = io.BytesIO()
                    converted.save(buf, format="PNG", optimize=True)
                finally:
                    if converted is not opened:
                        converted.close()
        except (
            UnidentifiedImageError,
            Image.DecompressionBombError,
            OSError,
            ValueError,
            TypeError,
            OverflowError,
            SyntaxError,
            EOFError,
            MemoryError,
        ):
            return _unavailable("media_unavailable")

        encoded = base64.b64encode(buf.getvalue()).decode("ascii")
        return {
            "run_id": run_id,
            "evidence_id": evidence_id,
            "available": True,
            "data_url": f"data:image/png;base64,{encoded}",
            "mime": "image/png",
            "width": out_w,
            "height": out_h,
            "reason": None,
        }

    def _effective_export_options(self, options: ExportOptions | None) -> ExportOptions:
        selected = options or ExportOptions()
        if not isinstance(selected, ExportOptions):
            raise TypeError("options must be ExportOptions or None")
        if selected.redact and not selected.redact_terms and self._redact_terms:
            return replace(selected, redact_terms=self._redact_terms)
        return selected

    def _invalidate_png_preview(self, run_id: str) -> None:
        with self._lock:
            stale = [key for key in self._png_preview_cache if key[0] == run_id]
            for key in stale:
                self._png_preview_cache.pop(key, None)

    def _png_preview_cache_key(
        self,
        run_id: str,
        report: AnalysisReport,
        options: ExportOptions,
    ) -> tuple[Any, ...]:
        sections_sig = tuple(
            (name, sec.status, sec.reason, sec.diagnostics)
            for name, sec in sorted(report.sections.items())
        )
        dynamic_digest = hashlib.sha256(
            json.dumps(
                _plain_json({
                    "selected_quotes": report.selected_quotes,
                    "banter": report.banter,
                    "member_focus": report.member_focus,
                }),
                ensure_ascii=False,
                sort_keys=True,
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        report_signature = (
            report.report_version,
            report.snapshot_id,
            report.run_status,
            report.group_name,
            sections_sig,
            self._file_signature(self._quote_selection_path(run_id)),
            self._file_signature(self._banter_cache_path(run_id)),
            dynamic_digest,
        )
        return (run_id, report_signature, options)

    def preview_export(
        self,
        run_id: str,
        *,
        format: str = "html",
        options: ExportOptions | None = None,
        render_preview: bool = False,
    ) -> RedactionPreview:
        if not isinstance(render_preview, bool):
            raise ValueError("render_preview must be a boolean")
        report = self.report(run_id)
        selected = self._effective_export_options(options)
        if format == "png" and render_preview:
            cache_key = self._png_preview_cache_key(run_id, report, selected)
            with self._lock:
                cached = self._png_preview_cache.pop(cache_key, None)
                if cached is not None:
                    self._png_preview_cache[cache_key] = cached
                    return cached
            rendered = build_export_preview(
                report,
                format=format,
                options=selected,
                destination="local_file",
                include_png_preview=True,
            )
            if report.run_status in ("succeeded", "partial", "failed", "cancelled", "interrupted"):
                with self._lock:
                    self._png_preview_cache.pop(cache_key, None)
                    self._png_preview_cache[cache_key] = rendered
                    while len(self._png_preview_cache) > _MAX_PNG_PREVIEW_CACHE:
                        self._png_preview_cache.pop(next(iter(self._png_preview_cache)))
            return rendered
        return build_export_preview(
            report,
            format=format,
            options=selected,
            destination="local_file",
            include_png_preview=render_preview,
        )
    def export_report(
        self,
        run_id: str,
        *,
        format: str = "html",
        options: ExportOptions | None = None,
        save: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(save, bool):
            raise ValueError("save must be a boolean")
        report = self.report(run_id)
        selected = self._effective_export_options(options)
        if format == "png":
            raw_bytes = export_report_png(report, selected)
            content: str = base64.b64encode(raw_bytes).decode("ascii")
            encoding = "base64"
            byte_len = len(raw_bytes)
        else:
            content = (
                export_report_html(report, selected)
                if format == "html"
                else export_report_json(report, selected)
            )
            encoding = "utf-8"
            byte_len = len(content.encode("utf-8"))
        preview = build_export_preview(
            report,
            format=format,
            options=selected,
            destination="local_file",
            precomputed_bytes=byte_len,
        )
        relative_path: str | None = None
        if save:
            run_dir = self.analysis_service.run_workspace(run_id)
            filename = f"report.{format}"
            write_report_export(report, run_dir, filename, format=format, options=selected)
            relative_path = filename
        return {
            "run_id": run_id,
            "format": format,
            "encoding": encoding,
            "redaction_preview": preview.to_dict(),
            "content": content,
            "relative_path": relative_path,
        }

    def export_report_to(
        self,
        run_id: str,
        directory: Path | str,
        *,
        format: str = "html",
        options: ExportOptions | None = None,
    ) -> dict[str, Any]:
        if format not in ("html", "json", "png"):
            raise ValueError("format must be 'html', 'json' or 'png'")
        target = Path(directory).expanduser()
        if not target.is_absolute():
            raise ValueError("export directory must be absolute")
        target = target.resolve()
        target.mkdir(parents=True, exist_ok=True)
        if not target.is_dir():
            raise ValueError("export directory must be a directory")
        report = self.report(run_id)
        selected = self._effective_export_options(options)
        if format == "png":
            raw_bytes = export_report_png(report, selected)
        else:
            content = (
                export_report_html(report, selected)
                if format == "html"
                else export_report_json(report, selected)
            )
            raw_bytes = content.encode("utf-8")
        preview = build_export_preview(
            report,
            format=format,
            options=selected,
            destination="local_file",
            precomputed_bytes=len(raw_bytes),
        )
        if selected.include_group_identity:
            name = report.group_name or report.group_id or "report"
            if selected.redact:
                name = redact_text(name, max_chars=120, terms=selected.redact_terms)
        else:
            name = "report"
        path = _unique_export_path(target, name, format)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_bytes(raw_bytes)
        ensure_private_file(temporary)
        os.replace(temporary, path)
        ensure_private_file(path)
        return {
            "run_id": run_id,
            "format": format,
            "redaction_preview": preview.to_dict(),
            "path": str(path),
            "filename": path.name,
            "bytes": len(raw_bytes),
        }

    def delete_run(self, run_id: str) -> bool:
        if self.analysis_service.get(run_id) is None:
            raise WorkflowRunNotFound("unknown analysis run")
        try:
            deleted = self.analysis_service.delete_run(run_id)
        except ValueError as error:
            raise WorkflowError(str(error)) from error
        with self._lock:
            self._run_snapshots.pop(run_id, None)
            self._run_ai_requests.pop(run_id, None)
            self._report_cache.clear()
            stale_png = [key for key in self._png_preview_cache if key[0] == run_id]
            for key in stale_png:
                self._png_preview_cache.pop(key, None)
        return deleted

    def status(self, run_id: str) -> RunView:
        record = self.analysis_service.get(run_id)
        if record is None:
            raise WorkflowRunNotFound("unknown analysis run")
        return _run_view(record)

    def cancel(self, run_id: str) -> bool:
        if self.analysis_service.get(run_id) is None:
            raise WorkflowRunNotFound("unknown analysis run")
        return self.analysis_service.cancel(run_id)

    def list_runs(self, limit: int = 20) -> tuple[RunView, ...]:
        limit = _bounded_int("limit", limit, 1, 1000)
        return tuple(_run_view(record) for record in self.analysis_service.list_runs(limit))

    def close(self) -> None:
        with self._lock:
            self._previews.clear()
            self._run_snapshots.clear()
            self._run_ai_requests.clear()
            self._member_cache.clear()
            self._report_cache.clear()
            self._png_preview_cache.clear()
            self._group_names.clear()


class WorkflowActions:
    """Bridge-ready dispatcher; the host registers these actions later."""

    def __init__(self, workflow: WorkflowService) -> None:
        if not isinstance(workflow, WorkflowService):
            raise TypeError("workflow must be a WorkflowService")
        self.workflow = workflow

    def dispatch(self, action: str, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if not isinstance(action, str) or not action:
            raise WorkflowError("action must be a non-empty string")
        payload = {} if payload is None else payload
        if not isinstance(payload, Mapping):
            raise WorkflowError("payload must be a mapping")
        if action == "chatlens_groups":
            return {"groups": [group.to_dict() for group in self.workflow.list_groups()]}
        if action == "chatlens_group_members":
            group_id = payload.get("group_id")
            if not isinstance(group_id, str) or not group_id:
                raise WorkflowError("group_id must be a non-empty string")
            time_range = _parse_time_range(payload.get("start"), payload.get("end"))
            return {
                "group_id": group_id,
                "members": self.workflow.list_group_members(group_id, time_range),
            }
        if action == "chatlens_member_focus":
            run_id = _run_id(payload)
            focus_senders = payload.get("focus_senders")
            if focus_senders is None:
                raise WorkflowError("focus_senders must be a sequence of strings")
            return self.workflow.set_member_focus(run_id, focus_senders)
        if action in ("chatlens_preview", "chatlens_coverage"):
            group_id = payload.get("group_id")
            if not isinstance(group_id, str) or not group_id:
                raise WorkflowError("group_id must be a non-empty string")
            time_range = _parse_time_range(payload.get("start"), payload.get("end"))
            options = _parse_options(payload.get("options"))
            preview = self.workflow.preview(group_id, time_range, options)
            return preview.to_dict()
        if action == "chatlens_periods":
            try:
                kind = _parse_period_kind(payload.get("kind", "week"))
                start = _parse_anchor(payload.get("start"), "start")
                end = _parse_anchor(payload.get("end"), "end")
                timezone_name = payload.get("timezone_name", "Asia/Shanghai")
                offset = payload.get("utc_offset_minutes")
                limit = payload.get("limit")
                kwargs = {"timezone_name": timezone_name, "utc_offset_minutes": offset}
                if limit is not None:
                    kwargs["limit"] = limit
                periods = list_periods(kind, start, end, **kwargs)
            except PeriodError as error:
                raise WorkflowError(str(error)) from error
            return {"periods": [period.to_dict() for period in periods]}
        if action == "chatlens_period_preview":
            group_id = payload.get("group_id")
            if not isinstance(group_id, str) or not group_id:
                raise WorkflowError("group_id must be a non-empty string")
            try:
                period = _parse_period(payload)
            except PeriodError as error:
                raise WorkflowError(str(error)) from error
            preview = self.workflow.preview_period(
                group_id,
                period,
                _parse_options(payload.get("options")),
            )
            return preview.to_dict()
        if action == "chatlens_start":
            preview_id = payload.get("preview_id")
            if not isinstance(preview_id, str) or not preview_id:
                raise WorkflowError("preview_id must be a non-empty string")
            run_id = self.workflow.start(preview_id, options=_parse_options(payload.get("options")))
            return {"run_id": run_id}
        if action == "chatlens_status":
            return self.workflow.status(_run_id(payload)).to_dict()
        if action == "chatlens_cancel":
            return {"cancelled": self.workflow.cancel(_run_id(payload))}
        if action == "chatlens_runs":
            limit = payload.get("limit", 20)
            return {"runs": [run.to_dict() for run in self.workflow.list_runs(limit)]}
        if action == "chatlens_report":
            return self.workflow.report(_run_id(payload)).to_dict()
        if action == "chatlens_evidence":
            run_id = _run_id(payload)
            evidence_ids = payload.get("evidence_ids")
            if isinstance(evidence_ids, (str, bytes)) or not isinstance(evidence_ids, Sequence):
                raise WorkflowError("evidence_ids must be a sequence of strings")
            context_window = payload.get("context_window", 2)
            redact = payload.get("redact", False)
            max_items = payload.get("max_items", 100)
            try:
                records = self.workflow.evidence(
                    run_id,
                    evidence_ids,
                    context_window=context_window,
                    redact=redact,
                    max_items=max_items,
                )
            except (TypeError, ValueError) as error:
                raise WorkflowError(str(error)) from error
            return {"run_id": run_id, "records": [record.to_dict() for record in records]}
        if action == "chatlens_quote_candidates":
            run_id = _run_id(payload)
            limit = payload.get("limit", 30)
            try:
                candidates = self.workflow.quote_candidates(run_id, limit)
            except (TypeError, ValueError) as error:
                raise WorkflowError(str(error)) from error
            selected = self.workflow.selected_quotes(run_id)
            return {
                "quotes": [quote.to_dict() for quote in candidates],
                "selected_quotes": [quote.to_dict() for quote in selected],
                "selected_evidence_ids": [quote.evidence_id for quote in selected],
            }
        if action == "chatlens_quote_selection":
            quotes = self.workflow.selected_quotes(_run_id(payload))
            return {"quotes": [quote.to_dict() for quote in quotes]}
        if action == "chatlens_quote_save":
            run_id = _run_id(payload)
            evidence_ids = payload.get("evidence_ids")
            if evidence_ids is None:
                raise WorkflowError("evidence_ids must be a sequence of strings")
            quotes = self.workflow.save_quotes(run_id, evidence_ids)
            return {
                "quotes": [quote.to_dict() for quote in quotes],
                "evidence_ids": [quote.evidence_id for quote in quotes],
            }
        if action == "chatlens_export_preview":
            run_id = _run_id(payload)
            fmt = payload.get("format", "html")
            export_options = _extract_export_options(payload)
            raw_render_preview = payload.get("render_preview", False)
            render_preview = False if raw_render_preview is None else raw_render_preview
            try:
                return self.workflow.preview_export(
                    run_id,
                    format=fmt,
                    options=export_options,
                    render_preview=render_preview,
                ).to_dict()
            except (TypeError, ValueError) as error:
                raise WorkflowError(str(error)) from error
        if action == "chatlens_export_report":
            run_id = _run_id(payload)
            fmt = payload.get("format", "html")
            save = payload.get("save", False)
            export_options = _extract_export_options(payload)
            try:
                return self.workflow.export_report(
                    run_id,
                    format=fmt,
                    options=export_options,
                    save=save,
                )
            except (TypeError, ValueError) as error:
                raise WorkflowError(str(error)) from error
        if action == "chatlens_media_preview":
            run_id = _run_id(payload)
            evidence_id = payload.get("evidence_id")
            if not isinstance(evidence_id, str) or not evidence_id:
                raise WorkflowError("evidence_id must be a non-empty string")
            max_dim = payload.get("max_dim", 256)
            try:
                return self.workflow.media_preview(
                    run_id,
                    evidence_id,
                    max_dim=max_dim,
                )
            except (TypeError, ValueError) as error:
                raise WorkflowError(str(error)) from error
        if action == "chatlens_banter_generate":
            run_id = _run_id(payload)
            style = payload.get("style", "playful")
            target_sender = payload.get("target_sender")
            force = payload.get("force", False)
            return self.workflow.generate_banter(
                run_id,
                style=style,
                target_sender=target_sender,
                force=force,
            )
        if action == "chatlens_delete_run":
            return {"deleted": self.workflow.delete_run(_run_id(payload))}
        raise WorkflowError("unsupported action")

    def export_report_to(
        self,
        directory: Path | str,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        run_id = _run_id(payload)
        fmt = payload.get("format", "html")
        export_options = _extract_export_options(payload)
        try:
            return self.workflow.export_report_to(
                run_id,
                directory,
                format=fmt,
                options=export_options,
            )
        except (TypeError, ValueError) as error:
            raise WorkflowError(str(error)) from error


def _extract_export_options(payload: Mapping[str, Any]) -> ExportOptions:
    raw = payload.get("options")
    if raw is None:
        merged: dict[str, Any] = {}
    elif isinstance(raw, Mapping):
        merged = dict(raw)
    else:
        raise WorkflowError("export options must be a mapping")
    for key in ("include_canonical_urls", "title", "redact_terms"):
        if key not in merged and key in payload:
            merged[key] = payload[key]
    return _parse_export_options(merged if merged else None)


def _parse_export_options(value: Any) -> ExportOptions:
    if value is None:
        return ExportOptions()
    if not isinstance(value, Mapping):
        raise WorkflowError("export options must be a mapping")
    allowed = {
        "redact",
        "include_member_pseudonyms",
        "include_raw_images",
        "include_canonical_urls",
        "include_group_identity",
        "redact_terms",
        "title",
        "theme_mode",
        "accent",
        "banter_key",
    }
    if set(value) - allowed:
        raise WorkflowError("export options contain unknown keys")
    raw_title = value.get("title")
    if isinstance(raw_title, str) and not raw_title.strip():
        raw_title = None
    raw_terms = value.get("redact_terms", ())
    if raw_terms is None:
        raw_terms = ()
    try:
        return ExportOptions(
            redact=value.get("redact", True),
            include_member_pseudonyms=value.get("include_member_pseudonyms", False),
            include_raw_images=value.get("include_raw_images", False),
            include_canonical_urls=value.get("include_canonical_urls", False),
            include_group_identity=value.get("include_group_identity", False),
            redact_terms=raw_terms,
            title=raw_title,
            theme_mode=value.get("theme_mode", "light"),
            accent=value.get("accent", "violet"),
            banter_key=value.get("banter_key"),
        )
    except (TypeError, ValueError) as error:
        raise WorkflowError(str(error)) from error

def _run_id(payload: Mapping[str, Any]) -> str:
    run_id = payload.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise WorkflowError("run_id must be a non-empty string")
    return run_id


def _parse_options(value: Any) -> WorkflowOptions:
    if value is None:
        return WorkflowOptions()
    if not isinstance(value, Mapping):
        raise WorkflowError("options must be a mapping")
    allowed = {"consent", "include_forward_children", "ai_stages", "focus_senders"}
    if set(value) - allowed:
        raise WorkflowError("options contains unknown keys")
    try:
        return WorkflowOptions(
            consent=value.get("consent", False),
            include_forward_children=value.get("include_forward_children", False),
            ai_stages=value.get("ai_stages", ()),
            focus_senders=value.get("focus_senders", ()),
        )
    except (TypeError, ValueError) as error:
        raise WorkflowError(str(error)) from error


def _parse_period_kind(value: Any) -> PeriodKind:
    if not isinstance(value, str):
        raise PeriodError("kind must be 'week' or 'month'")
    try:
        return PeriodKind(value)
    except ValueError as error:
        raise PeriodError("kind must be 'week' or 'month'") from error


def _parse_anchor(value: Any, name: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise PeriodError(f"{name} must be an ISO timestamp string")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as error:
        raise PeriodError(f"{name} must be an ISO timestamp string") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise PeriodError(f"{name} must be timezone-aware")
    return parsed


def _parse_period(payload: Mapping[str, Any]) -> ReportPeriod:
    return period_for(
        _parse_period_kind(payload.get("kind", "week")),
        _parse_anchor(payload.get("anchor"), "anchor"),
        timezone_name=payload.get("timezone_name", "Asia/Shanghai"),
        utc_offset_minutes=payload.get("utc_offset_minutes"),
    )


def _parse_time_range(start: Any, end: Any) -> TimeRange | None:
    if start is None and end is None:
        return None
    if start is not None and not isinstance(start, str):
        raise WorkflowError("start must be an ISO timestamp string or None")
    if end is not None and not isinstance(end, str):
        raise WorkflowError("end must be an ISO timestamp string or None")
    try:
        start_value = datetime.fromisoformat(start) if start is not None else None
        end_value = datetime.fromisoformat(end) if end is not None else None
        return TimeRange(start=start_value, end=end_value)
    except (TypeError, ValueError) as error:
        raise WorkflowError("invalid analysis date range") from error
