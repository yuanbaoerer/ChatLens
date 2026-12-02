"""On-demand historical report periods.

CL-18 is deliberately not a scheduler: callers enumerate or select a week/
month, preview it through the existing consent workflow, and run it explicitly.
Period boundaries are local wall-clock boundaries and are exposed as half-open
UTC ``TimeRange`` values to the analyzers.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from enum import Enum
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from analytics.models import TimeRange

MAX_PERIODS = 240
_OFFSET_LIMIT_MINUTES = 14 * 60


class PeriodError(ValueError):
    """Raised when a requested historical period is invalid or unbounded."""


class PeriodKind(str, Enum):
    week = "week"
    month = "month"


def _zone(
    timezone_name: str,
    utc_offset_minutes: int | None,
) -> timezone | ZoneInfo:
    if not isinstance(timezone_name, str) or not timezone_name.strip():
        raise PeriodError("timezone_name must be a non-empty string")
    if utc_offset_minutes is not None:
        if (
            isinstance(utc_offset_minutes, bool)
            or not isinstance(utc_offset_minutes, int)
            or not -_OFFSET_LIMIT_MINUTES <= utc_offset_minutes <= _OFFSET_LIMIT_MINUTES
        ):
            raise PeriodError("utc_offset_minutes is out of range")
        return timezone(timedelta(minutes=utc_offset_minutes))
    try:
        return ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise PeriodError(
            "timezone data is unavailable; pass utc_offset_minutes on this host"
        ) from error


def _aware(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise PeriodError(f"{name} must be a timezone-aware datetime")
    return value


def _local_midnight(day: Any, zone: timezone | ZoneInfo) -> datetime:
    return datetime.combine(day, time.min, tzinfo=zone)


@dataclass(frozen=True)
class ReportPeriod:
    kind: PeriodKind
    start: datetime
    end: datetime
    timezone_name: str
    utc_offset_minutes: int | None
    label: str
    key: str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, PeriodKind):
            raise PeriodError("kind must be a PeriodKind")
        _aware(self.start, "start")
        _aware(self.end, "end")
        if self.start >= self.end:
            raise PeriodError("period start must be before end")
        for name in ("timezone_name", "label", "key"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise PeriodError(f"{name} must be a non-empty string")

    def time_range(self) -> TimeRange:
        return TimeRange(self.start, self.end)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "time_range": self.time_range().to_dict(),
            "timezone": self.timezone_name,
            "utc_offset_minutes": self.utc_offset_minutes,
            "label": self.label,
            "key": self.key,
        }


def _build(
    kind: PeriodKind,
    start: datetime,
    end: datetime,
    timezone_name: str,
    utc_offset_minutes: int | None,
) -> ReportPeriod:
    if kind is PeriodKind.week:
        iso = start.isocalendar()
        label = f"{iso.year:04d}-W{iso.week:02d}"
    else:
        label = f"{start.year:04d}-{start.month:02d}"
    offset = f"utc{utc_offset_minutes:+d}" if utc_offset_minutes is not None else "zone"
    key = (
        f"{kind.value}:{start.date().isoformat()}:{end.date().isoformat()}:"
        f"{timezone_name}:{offset}"
    )
    return ReportPeriod(kind, start, end, timezone_name, utc_offset_minutes, label, key)


def week_period(
    anchor: datetime,
    *,
    timezone_name: str = "Asia/Shanghai",
    utc_offset_minutes: int | None = None,
) -> ReportPeriod:
    """Monday 00:00 through next Monday 00:00 in local wall-clock time."""
    anchor = _aware(anchor, "anchor")
    zone = _zone(timezone_name, utc_offset_minutes)
    local = anchor.astimezone(zone)
    monday = local.date() - timedelta(days=local.weekday())
    start = _local_midnight(monday, zone)
    return _build(PeriodKind.week, start, start + timedelta(days=7), timezone_name, utc_offset_minutes)


def _next_month_start(start: datetime, zone: timezone | ZoneInfo) -> datetime:
    year, month = (start.year + 1, 1) if start.month == 12 else (start.year, start.month + 1)
    return _local_midnight(datetime(year, month, 1).date(), zone)


def month_period(
    anchor: datetime,
    *,
    timezone_name: str = "Asia/Shanghai",
    utc_offset_minutes: int | None = None,
) -> ReportPeriod:
    """First day 00:00 through the first day of the next month."""
    anchor = _aware(anchor, "anchor")
    zone = _zone(timezone_name, utc_offset_minutes)
    local = anchor.astimezone(zone)
    start = _local_midnight(local.date().replace(day=1), zone)
    end = _next_month_start(start, zone)
    return _build(PeriodKind.month, start, end, timezone_name, utc_offset_minutes)


def period_for(
    kind: PeriodKind,
    anchor: datetime,
    *,
    timezone_name: str = "Asia/Shanghai",
    utc_offset_minutes: int | None = None,
) -> ReportPeriod:
    if not isinstance(kind, PeriodKind):
        raise PeriodError("kind must be a PeriodKind")
    return (
        week_period(anchor, timezone_name=timezone_name, utc_offset_minutes=utc_offset_minutes)
        if kind is PeriodKind.week
        else month_period(anchor, timezone_name=timezone_name, utc_offset_minutes=utc_offset_minutes)
    )


def previous_period(period: ReportPeriod) -> ReportPeriod:
    if not isinstance(period, ReportPeriod):
        raise TypeError("period must be a ReportPeriod")
    zone = _zone(period.timezone_name, period.utc_offset_minutes)
    if period.kind is PeriodKind.week:
        start = period.start - timedelta(days=7)
    else:
        year, month = (period.start.year - 1, 12) if period.start.month == 1 else (
            period.start.year,
            period.start.month - 1,
        )
        start = _local_midnight(datetime(year, month, 1).date(), zone)
    return _build(
        period.kind,
        start,
        period.start,
        period.timezone_name,
        period.utc_offset_minutes,
    )


def next_period(period: ReportPeriod) -> ReportPeriod:
    if not isinstance(period, ReportPeriod):
        raise TypeError("period must be a ReportPeriod")
    zone = _zone(period.timezone_name, period.utc_offset_minutes)
    if period.kind is PeriodKind.week:
        start = period.end
        end = start + timedelta(days=7)
    else:
        start = period.end
        end = _next_month_start(start, zone)
    return _build(
        period.kind,
        start,
        end,
        period.timezone_name,
        period.utc_offset_minutes,
    )


def list_periods(
    kind: PeriodKind,
    start: datetime,
    end: datetime,
    *,
    timezone_name: str = "Asia/Shanghai",
    utc_offset_minutes: int | None = None,
    limit: int = MAX_PERIODS,
) -> tuple[ReportPeriod, ...]:
    """Enumerate periods overlapping ``[start, end)`` without silent truncation."""
    _aware(start, "start")
    _aware(end, "end")
    if start >= end:
        raise PeriodError("start must be before end")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_PERIODS:
        raise PeriodError(f"limit must be between 1 and {MAX_PERIODS}")
    zone = _zone(timezone_name, utc_offset_minutes)
    end_local = end.astimezone(zone)
    current = period_for(
        kind,
        start,
        timezone_name=timezone_name,
        utc_offset_minutes=utc_offset_minutes,
    )
    periods: list[ReportPeriod] = []
    while current.start < end_local:
        periods.append(current)
        if len(periods) > limit:
            raise PeriodError("requested period range exceeds the limit")
        current = next_period(current)
    return tuple(periods)
