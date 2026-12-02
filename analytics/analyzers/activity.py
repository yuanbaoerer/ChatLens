"""Deterministic group activity statistics for ChatLens reports.

The analyzer is network-free and exact: it counts analyzed messages, kinds,
senders and local-time hour/weekday/date buckets. Forward children are excluded
by default because they describe content inside one message rather than
separate group activity; ``include_forward_children=True`` includes them.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone as dt_timezone
from typing import Any, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from analytics.analyzer import (
    AnalysisContext,
    AnalysisResult,
    Analyzer,
    Cancellation,
    ProgressReporter,
)
from analytics.models import Snapshot

ANALYZER_ID = "activity.stats"
_MEDIA_KINDS = frozenset({"image", "emoji", "sticker", "video", "voice", "file"})


def _bounded_int(raw: Mapping[str, Any], key: str, default: int, minimum: int, maximum: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{key} must be an integer between {minimum} and {maximum}")
    return value


@dataclass(frozen=True)
class _Config:
    include_forward_children: bool = False
    max_senders: int = 50
    max_dates: int = 400
    max_evidence_ids: int = 5000
    utc_offset_minutes: int | None = None

    @classmethod
    def from_context(cls, context: AnalysisContext) -> "_Config":
        raw = context.config
        include_forward = raw.get("include_forward_children", False)
        if not isinstance(include_forward, bool):
            raise ValueError("include_forward_children must be a boolean")
        offset = raw.get("utc_offset_minutes")
        if offset is not None and (
            isinstance(offset, bool)
            or not isinstance(offset, int)
            or not -720 <= offset <= 840
        ):
            raise ValueError("utc_offset_minutes must be an integer between -720 and 840 or None")
        return cls(
            include_forward_children=include_forward,
            max_senders=_bounded_int(raw, "max_senders", 50, 1, 1000),
            max_dates=_bounded_int(raw, "max_dates", 400, 1, 3660),
            max_evidence_ids=_bounded_int(raw, "max_evidence_ids", 5000, 1, 100_000),
            utc_offset_minutes=offset,
        )


@dataclass(frozen=True)
class _Occurrence:
    evidence_id: str
    kind: str
    sender: str
    sent_at: datetime
    has_media: bool
    has_link: bool
    has_forward: bool
    has_reply: bool


def _iter_children(children, fallback: datetime):
    stack = [(child, fallback) for child in reversed(children)]
    while stack:
        child, fallback_sent_at = stack.pop()
        sent_at = child.sent_at or fallback_sent_at
        yield child, sent_at
        for nested in reversed(child.forward_children):
            stack.append((nested, sent_at))


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(dt_timezone.utc).isoformat() if value is not None else None


def _busiest(counter: Counter, key_transform=None):
    if not counter:
        return None
    if key_transform is None:
        key, count = min(counter.items(), key=lambda item: (-item[1], item[0]))
    else:
        key, count = min(counter.items(), key=lambda item: (-item[1], key_transform(item[0])))
    return key, count


class ActivityAnalyzer(Analyzer):
    """Exact local-time activity counts with bounded sender/date output."""

    analyzer_id = ANALYZER_ID
    version = "1"
    prerequisites = ()
    supported_message_types = frozenset()
    estimated_workload = 1
    cacheable = True

    def run(
        self,
        snapshot: Snapshot,
        context: AnalysisContext,
        cancellation: Cancellation,
        progress: ProgressReporter,
    ) -> AnalysisResult:
        config = _Config.from_context(context)
        if config.utc_offset_minutes is not None:
            zone = dt_timezone(timedelta(minutes=config.utc_offset_minutes))
            timezone_source = "configured_offset"
            timezone_fallback = False
        else:
            try:
                zone = ZoneInfo(snapshot.timezone)
                timezone_source = "zoneinfo"
                timezone_fallback = False
            except (ZoneInfoNotFoundError, ValueError):
                zone = dt_timezone.utc
                timezone_source = "utc_fallback"
                timezone_fallback = True

        occurrences: list[_Occurrence] = []
        forward_child_count = 0
        expected = len(snapshot.messages)
        for index, message in enumerate(snapshot.messages):
            cancellation.check()
            if index % 64 == 0 and expected:
                progress(min(0.9, 0.9 * index / expected), "scanning activity")
            occurrences.append(_Occurrence(
                evidence_id=message.message_id,
                kind=message.kind,
                sender=message.sender_pseudonym,
                sent_at=message.sent_at,
                has_media=bool(message.media_refs),
                has_link=message.link_meta is not None or message.kind in ("link", "miniprogram"),
                has_forward=bool(message.forward_children),
                has_reply=message.reply_to is not None,
            ))
            for child, sent_at in _iter_children(message.forward_children, message.sent_at):
                forward_child_count += 1
                if config.include_forward_children:
                    occurrences.append(_Occurrence(
                        evidence_id=child.child_id,
                        kind=child.kind,
                        sender=child.sender_pseudonym,
                        sent_at=sent_at,
                        has_media=bool(child.media_refs),
                        has_link=child.link_meta is not None or child.kind in ("link", "miniprogram"),
                        has_forward=bool(child.forward_children),
                        has_reply=child.reply_to is not None,
                    ))
        cancellation.check()
        progress(0.95, "summarizing activity")

        by_kind: Counter[str] = Counter()
        by_sender: Counter[str] = Counter()
        by_hour: Counter[int] = Counter()
        by_weekday: Counter[int] = Counter()
        by_date: Counter[str] = Counter()
        media_messages = 0
        link_messages = 0
        forward_messages = 0
        reply_messages = 0
        first_at: datetime | None = None
        last_at: datetime | None = None

        for occurrence in occurrences:
            local = occurrence.sent_at.astimezone(zone)
            by_kind[occurrence.kind] += 1
            by_sender[occurrence.sender] += 1
            by_hour[local.hour] += 1
            by_weekday[local.weekday()] += 1
            by_date[local.date().isoformat()] += 1
            media_messages += occurrence.has_media or occurrence.kind in _MEDIA_KINDS
            link_messages += occurrence.has_link
            forward_messages += occurrence.has_forward
            reply_messages += occurrence.has_reply
            if first_at is None or occurrence.sent_at < first_at:
                first_at = occurrence.sent_at
            if last_at is None or occurrence.sent_at > last_at:
                last_at = occurrence.sent_at

        sorted_dates = sorted(by_date.items())
        shown_dates = sorted_dates[: config.max_dates]
        dates_truncated = max(0, len(sorted_dates) - len(shown_dates))
        sender_items = sorted(by_sender.items(), key=lambda item: (-item[1], item[0]))
        shown_senders = sender_items[: config.max_senders]
        senders_truncated = max(0, len(sender_items) - len(shown_senders))
        busiest_hour = _busiest(by_hour)
        busiest_weekday = _busiest(by_weekday)
        busiest_date = _busiest(by_date)

        analyzed_ids = sorted({occurrence.evidence_id for occurrence in occurrences})
        evidence_truncated = max(0, len(analyzed_ids) - config.max_evidence_ids)
        span_seconds = (
            int(round((last_at - first_at).total_seconds()))
            if first_at is not None and last_at is not None
            else 0
        )
        diagnostics: list[str] = []
        if timezone_fallback:
            diagnostics.append("invalid_timezone_fallback")
        if dates_truncated:
            diagnostics.append(f"dates_truncated:{dates_truncated}")
        if senders_truncated:
            diagnostics.append(f"senders_truncated:{senders_truncated}")
        if evidence_truncated:
            diagnostics.append(f"evidence_ids_truncated:{evidence_truncated}")
        if not occurrences:
            diagnostics.append("empty_snapshot")

        activity = {
            "timezone": snapshot.timezone,
            "timezone_source": timezone_source,
            "timezone_fallback": timezone_fallback,
            "messages_analyzed": len(occurrences),
            "top_level_messages": len(snapshot.messages),
            "forward_child_messages": forward_child_count,
            "unique_senders": len(by_sender),
            "active_days": len(by_date),
            "first_message_at": _iso(first_at),
            "last_message_at": _iso(last_at),
            "span_seconds": span_seconds,
            "media_messages": media_messages,
            "link_messages": link_messages,
            "forward_messages": forward_messages,
            "reply_messages": reply_messages,
            "by_kind": {key: by_kind[key] for key in sorted(by_kind)},
            "hour_distribution": [by_hour.get(hour, 0) for hour in range(24)],
            "weekday_distribution": [by_weekday.get(day, 0) for day in range(7)],
            "date_counts": [{"date": date, "count": count} for date, count in shown_dates],
            "top_senders": [{"sender": sender, "count": count} for sender, count in shown_senders],
            "busiest_hour": (
                {"hour": busiest_hour[0], "count": busiest_hour[1]}
                if busiest_hour is not None else None
            ),
            "busiest_weekday": (
                {"weekday": busiest_weekday[0], "count": busiest_weekday[1]}
                if busiest_weekday is not None else None
            ),
            "busiest_date": (
                {"date": busiest_date[0], "count": busiest_date[1]}
                if busiest_date is not None else None
            ),
        }
        coverage = {
            "messages_analyzed": len(occurrences),
            "top_level_messages": len(snapshot.messages),
            "forward_child_messages": forward_child_count,
            "include_forward_children": config.include_forward_children,
            "unique_senders": len(by_sender),
            "active_days": len(by_date),
            "dates_returned": len(shown_dates),
            "dates_truncated": dates_truncated,
            "senders_returned": len(shown_senders),
            "senders_truncated": senders_truncated,
            "evidence_ids_returned": min(len(analyzed_ids), config.max_evidence_ids),
            "evidence_ids_truncated": evidence_truncated,
        }
        output = {
            "analyzer": self.analyzer_id,
            "version": self.version,
            "config": {
                "include_forward_children": config.include_forward_children,
                "max_senders": config.max_senders,
                "max_dates": config.max_dates,
                "max_evidence_ids": config.max_evidence_ids,
                "utc_offset_minutes": config.utc_offset_minutes,
            },
            "coverage": coverage,
            "activity": activity,
        }
        return AnalysisResult(
            output=output,
            evidence_ids=tuple(analyzed_ids[: config.max_evidence_ids]),
            diagnostics=tuple(diagnostics),
        )
