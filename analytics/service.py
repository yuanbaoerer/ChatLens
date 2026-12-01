"""GUI-facing workflow facade for ChatLens.

This module is the typed seam between the existing pywebview bridge and the
analysis service. It deliberately contains no HTTP server, no GUI toolkit and no
detector logic: the bridge only forwards typed actions.

CL-11 wires group selection, date-range coverage preview, consent, background
start, progress polling and cancellation. AI stages (Jev/objective-roast/topics)
are declared unavailable here because provider pipelines are wired in later
phases; the preview says so and start refuses rather than pretending to run them.
"""
from __future__ import annotations

import math
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import MappingProxyType
from typing import Any

from analytics.adapters.base import ChatSourceAdapter
from analytics.analysis_service import AnalysisService
from analytics.analysis_store import RunRecord, RunStatus, StageRecord, StageStatus
from analytics.analyzer import AnalysisContext
from analytics.models import GroupInfo, Snapshot, TimeRange, TypeCoverage

AI_STAGES = frozenset({"jev", "objective_roast", "topics"})
_MEDIA_TOTAL_KEYS = ("eligible", "readable", "missing", "unsupported", "failed", "not_requested")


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


@dataclass(frozen=True)
class WorkflowOptions:
    """User-selected workflow options; consent is explicitly opt-in."""

    consent: bool = False
    include_forward_children: bool = False
    ai_stages: tuple[str, ...] = ()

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

    def to_dict(self) -> dict[str, Any]:
        return {
            "consent": self.consent,
            "include_forward_children": self.include_forward_children,
            "ai_stages": list(self.ai_stages),
        }


@dataclass(frozen=True)
class GroupOption:
    source_id: str
    account_scope: str
    group_id: str
    display_name: str
    message_count_hint: int | None = None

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

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "account_scope": self.account_scope,
            "group_id": self.group_id,
            "display_name": self.display_name,
            "message_count_hint": self.message_count_hint,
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
        self.source = source
        self.analysis_service = analysis_service
        self.preview_ttl_seconds = float(preview_ttl_seconds)
        self.max_previews = max_previews
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._previews: dict[str, _PreviewEntry] = {}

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
            ))
        return tuple(sorted(groups, key=lambda item: (item.display_name.casefold(), item.group_id)))

    def _consent_preview(self, options: WorkflowOptions) -> ConsentPreview:
        warnings: list[str] = []
        if options.ai_stages:
            warnings.append("requested_ai_stages_unavailable")
        return ConsentPreview(
            required=True,
            destination="local_device",
            network_required=False,
            data_categories=(
                "message_text",
                "sender_pseudonyms",
                "timestamps",
                "media_metadata",
                "link_titles",
            ),
            providers=(),
            requested_ai_stages=options.ai_stages,
            available_ai_stages=(),
            estimated_calls=0,
            estimated_input_tokens=0,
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
            consent=self._consent_preview(options),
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
        if selected.ai_stages:
            raise WorkflowUnavailable("requested AI stages are not available in this build")
        context = AnalysisContext(
            config_version="cl-11-gui-v1",
            config={"include_forward_children": selected.include_forward_children},
        )
        run_id = self.analysis_service.submit(entry.snapshot, context)
        with self._lock:
            self._previews.pop(preview_id, None)
        return run_id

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


class WorkflowActions:
    """Bridge-ready dispatcher; the host registers these actions later."""

    def __init__(self, workflow: WorkflowService) -> None:
        if not isinstance(workflow, WorkflowService):
            raise TypeError("workflow must be a WorkflowService")
        self.workflow = workflow

    def dispatch(self, action: str, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if not isinstance(action, str) or not action:
            raise WorkflowError("action must be a non-empty string")
        payload = payload or {}
        if not isinstance(payload, Mapping):
            raise WorkflowError("payload must be a mapping")
        if action == "chatlens_groups":
            return {"groups": [group.to_dict() for group in self.workflow.list_groups()]}
        if action in ("chatlens_preview", "chatlens_coverage"):
            group_id = payload.get("group_id")
            if not isinstance(group_id, str) or not group_id:
                raise WorkflowError("group_id must be a non-empty string")
            time_range = _parse_time_range(payload.get("start"), payload.get("end"))
            options = _parse_options(payload.get("options"))
            preview = self.workflow.preview(group_id, time_range, options)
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
        raise WorkflowError("unsupported action")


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
    allowed = {"consent", "include_forward_children", "ai_stages"}
    if set(value) - allowed:
        raise WorkflowError("options contains unknown keys")
    try:
        return WorkflowOptions(
            consent=value.get("consent", False),
            include_forward_children=value.get("include_forward_children", False),
            ai_stages=value.get("ai_stages", ()),
        )
    except (TypeError, ValueError) as error:
        raise WorkflowError(str(error)) from error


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
