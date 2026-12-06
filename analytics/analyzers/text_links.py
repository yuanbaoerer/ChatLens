"""Deterministic exact duplicate detection for text, links and forward content.

Text is normalized with NFKC and collapsed whitespace while preserving case,
numbers, negation and punctuation. Links are grouped by canonical http(s) URL
with only known tracking parameters removed; titles alone are never a key.
Non-empty, non-truncated merged forwards (``chatrecord``) with resolvable
children are grouped by normalized bundle signature and attributed to the
forwarding member; duplicate bundle occurrences do not double-count children.
Short conversational phrases are emitted separately from informational text.

Configuration (``AnalysisContext.config``):
- ``short_text_max_chars``: 1..1000, default 12.
- ``max_url_length``: 1..100000, default 4096.
- ``max_clusters`` / ``max_member_ids`` / ``max_evidence_ids``: bounded output.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from analytics.analyzer import (
    AnalysisContext,
    AnalysisResult,
    Analyzer,
    Cancellation,
    ProgressReporter,
)
from analytics.models import ForwardChild, LinkMeta, MediaQuality, MediaRole, MediaStatus, Snapshot

ANALYZER_ID = "text.links.duplicates"
_ALLOWED_SCHEMES = frozenset({"http", "https"})
_TRACKING_PARAMS = frozenset({
    "fbclid", "gclid", "dclid", "gbraid", "wbraid", "msclkid", "yclid",
    "mc_cid", "mc_eid", "mkt_tok", "igshid", "si", "spm", "scm",
    "_hsenc", "_hsmi",
})
_PLACEHOLDER_TEXT = frozenset({
    "[图片]", "[表情]", "[动画表情]", "[链接]", "[视频]", "[语音]", "[文件]",
    "[位置]", "[名片]", "[红包]", "[转账]", "[小程序]", "[聊天记录]", "[音乐]",
})
_IMAGE_KINDS = frozenset({"image", "emoji", "sticker"})
_MAX_REPEAT_SENDERS = 50
_MAX_SAMPLE_EVIDENCE_IDS = 8
_KIND_STAT_KEYS = (
    "owners",
    "eligible",
    "analyzed",
    "blank",
    "placeholder",
    "short_occurrences",
    "long_occurrences",
    "missing_url",
    "unsupported_scheme",
    "userinfo",
    "url_too_long",
    "invalid_url",
    "host_missing",
    "clusters",
    "short_clusters",
    "duplicate_occurrences",
    "short_duplicate_occurrences",
)


def _bounded_int(raw: Mapping[str, Any], key: str, default: int, minimum: int, maximum: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{key} must be an integer between {minimum} and {maximum}")
    return value


@dataclass(frozen=True)
class _Config:
    short_text_max_chars: int = 12
    max_url_length: int = 4096
    max_clusters: int = 1000
    max_member_ids: int = 1000
    max_evidence_ids: int = 5000

    @classmethod
    def from_context(cls, context: AnalysisContext) -> "_Config":
        raw = context.config
        return cls(
            short_text_max_chars=_bounded_int(raw, "short_text_max_chars", 12, 1, 1000),
            max_url_length=_bounded_int(raw, "max_url_length", 4096, 1, 100_000),
            max_clusters=_bounded_int(raw, "max_clusters", 1000, 1, 100_000),
            max_member_ids=_bounded_int(raw, "max_member_ids", 1000, 1, 100_000),
            max_evidence_ids=_bounded_int(raw, "max_evidence_ids", 5000, 1, 100_000),
        )


@dataclass(frozen=True)
class _Owner:
    evidence_id: str
    text: str
    sender: str
    sent_at: datetime
    kind: str
    link_meta: LinkMeta | None
    children: tuple[ForwardChild, ...]
    top_evidence_id: str
    top_sender: str
    top_sent_at: datetime


@dataclass(frozen=True)
class _TextOccurrence:
    evidence_id: str
    text: str
    sender: str
    sent_at: datetime
    short_form: bool
    top_evidence_id: str
    top_sender: str


@dataclass(frozen=True)
class _LinkOccurrence:
    evidence_id: str
    canonical_url: str
    host: str
    title: str
    sender: str
    sent_at: datetime
    top_evidence_id: str
    top_sender: str


@dataclass(frozen=True)
class _ForwardOccurrence:
    evidence_id: str
    bundle_signature: str
    item_count: int
    sender: str
    sent_at: datetime


def _new_kind_stats() -> dict[str, int]:
    return {key: 0 for key in _KIND_STAT_KEYS}


def _new_forward_stats() -> dict[str, int]:
    return {
        "owners": 0,
        "eligible": 0,
        "analyzed": 0,
        "empty": 0,
        "truncated": 0,
        "unresolved_child": 0,
        "clusters": 0,
        "duplicate_occurrences": 0,
    }


def _normalize_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(text or "")).split())


def _normalize_title(title: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(title or "")).split())


def _is_tracking_param(name: str) -> bool:
    lowered = name.lower()
    return lowered in _TRACKING_PARAMS or lowered.startswith("utm_")


def _canonicalize_url(raw: str, max_length: int) -> tuple[str | None, str | None, str | None]:
    text = str(raw or "").strip()
    if not text:
        return None, None, "missing_url"
    if len(text) > max_length:
        return None, None, "url_too_long"
    if any(ord(character) < 32 for character in text):
        return None, None, "invalid_url"
    try:
        parsed = urlsplit(text)
        scheme = parsed.scheme.lower()
        if scheme not in _ALLOWED_SCHEMES:
            return None, None, "unsupported_scheme"
        if parsed.username is not None or parsed.password is not None:
            return None, None, "userinfo"
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None, None, "invalid_url"
    if not host:
        return None, None, "host_missing"
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    host = host.lower()
    netloc = f"[{host}]" if ":" in host and not host.startswith("[") else host
    if port is not None:
        netloc += f":{port}"
    try:
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
    except ValueError:
        return None, None, "invalid_url"
    query = urlencode(
        [(name, value) for name, value in pairs if not _is_tracking_param(name)],
        doseq=True,
    )
    canonical = urlunsplit((scheme, netloc, parsed.path or "/", query, parsed.fragment))
    return canonical, host, None


def _cluster_id(prefix: str, value: str, snapshot: Snapshot) -> str:
    secret = f"{ANALYZER_ID}:{snapshot.snapshot_id}".encode("utf-8")
    digest = hmac.new(secret, value.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    return f"{prefix}:{digest}"


def _normalize_sha256(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if len(normalized) != 64 or any(character not in "0123456789abcdef" for character in normalized):
        return None
    return normalized


def _forward_bundle_signature(
    children: tuple[ForwardChild, ...],
    max_url_length: int,
) -> tuple[str | None, str | None]:
    if not children:
        return None, "empty"
    items: list[list[str]] = []
    for child in children:
        if child.truncated:
            return None, "truncated"
        is_link = child.link_meta is not None or child.kind in ("link", "miniprogram")
        if is_link:
            link = child.link_meta
            canonical, _host, reason = _canonicalize_url(
                link.url if link is not None else "",
                max_url_length,
            )
            if reason is not None or canonical is None:
                return None, "unresolved_child"
            items.append(["link", canonical])
            continue
        if child.kind == "chatrecord":
            nested_sig, nested_reason = _forward_bundle_signature(
                child.forward_children,
                max_url_length,
            )
            if nested_sig is None:
                return None, nested_reason or "unresolved_child"
            items.append(["chatrecord", nested_sig])
            continue
        if child.kind in _IMAGE_KINDS:
            media_hash: str | None = None
            for ref in child.media_refs:
                if ref.role is MediaRole.thumbnail or ref.quality is MediaQuality.thumbnail:
                    continue
                if ref.status is not MediaStatus.readable:
                    continue
                media_hash = _normalize_sha256(ref.content_hash)
                if media_hash is not None:
                    break
            if media_hash is None:
                return None, "unresolved_child"
            items.append(["media", media_hash])
            continue
        if child.kind == "text":
            normalized = _normalize_text(child.text)
            if not normalized or normalized in _PLACEHOLDER_TEXT:
                return None, "unresolved_child"
            items.append(["text", normalized])
            continue
        return None, "unresolved_child"
    encoded = json.dumps(items, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest(), None


def _iter_owners(
    snapshot: Snapshot,
    *,
    skip_children_for: frozenset[str] = frozenset(),
) -> tuple[list[_Owner], int]:
    owners: list[_Owner] = []
    stack = [
        _Owner(
            evidence_id=message.message_id,
            text=message.text,
            sender=message.sender_pseudonym,
            sent_at=message.sent_at,
            kind=message.kind,
            link_meta=message.link_meta,
            children=() if message.message_id in skip_children_for else message.forward_children,
            top_evidence_id=message.message_id,
            top_sender=message.sender_pseudonym,
            top_sent_at=message.sent_at,
        )
        for message in reversed(snapshot.messages)
    ]
    while stack:
        owner = stack.pop()
        owners.append(owner)
        for child in reversed(owner.children):
            stack.append(_Owner(
                evidence_id=child.child_id,
                text=child.text,
                sender=child.sender_pseudonym,
                sent_at=child.sent_at or owner.sent_at,
                kind=child.kind,
                link_meta=child.link_meta,
                children=child.forward_children,
                top_evidence_id=owner.top_evidence_id,
                top_sender=owner.top_sender,
                top_sent_at=owner.top_sent_at,
            ))
    return owners, len(snapshot.messages)


def _text_cluster(
    group: list[_TextOccurrence],
    prefix: str,
    snapshot: Snapshot,
    max_member_ids: int,
) -> dict[str, Any]:
    group = sorted(group, key=lambda item: (item.sent_at, item.evidence_id))
    evidence_ids = sorted({item.evidence_id for item in group})
    return {
        "cluster_id": _cluster_id(prefix, group[0].text, snapshot),
        "content_kind": "text",
        "relation": "exact_duplicate",
        "representative_evidence_id": group[0].evidence_id,
        "member_evidence_ids": evidence_ids[:max_member_ids],
        "member_ids_truncated": len(evidence_ids) > max_member_ids,
        "occurrence_count": len(group),
        "unique_sender_count": len({item.sender for item in group}),
        "first_seen": _iso(group[0].sent_at),
        "last_seen": _iso(group[-1].sent_at),
        "text_length": len(group[0].text),
        "short_form": group[0].short_form,
    }


def _link_cluster(
    group: list[_LinkOccurrence],
    snapshot: Snapshot,
    max_member_ids: int,
) -> dict[str, Any]:
    group = sorted(group, key=lambda item: (item.sent_at, item.evidence_id))
    evidence_ids = sorted({item.evidence_id for item in group})
    return {
        "cluster_id": _cluster_id("link", group[0].canonical_url, snapshot),
        "content_kind": "link",
        "relation": "exact_duplicate",
        "representative_evidence_id": group[0].evidence_id,
        "member_evidence_ids": evidence_ids[:max_member_ids],
        "member_ids_truncated": len(evidence_ids) > max_member_ids,
        "occurrence_count": len(group),
        "unique_sender_count": len({item.sender for item in group}),
        "first_seen": _iso(group[0].sent_at),
        "last_seen": _iso(group[-1].sent_at),
        "canonical_url": group[0].canonical_url,
        "host": group[0].host,
        "title_variant_count": len({item.title for item in group}),
    }


def _forward_cluster(
    group: list[_ForwardOccurrence],
    snapshot: Snapshot,
    max_member_ids: int,
) -> dict[str, Any]:
    group = sorted(group, key=lambda item: (item.sent_at, item.evidence_id))
    evidence_ids = sorted({item.evidence_id for item in group})
    return {
        "cluster_id": _cluster_id("forward", group[0].bundle_signature, snapshot),
        "content_kind": "forward",
        "relation": "exact_duplicate",
        "representative_evidence_id": group[0].evidence_id,
        "member_evidence_ids": evidence_ids[:max_member_ids],
        "member_ids_truncated": len(evidence_ids) > max_member_ids,
        "occurrence_count": len(group),
        "unique_sender_count": len({item.sender for item in group}),
        "first_seen": _iso(group[0].sent_at),
        "last_seen": _iso(group[-1].sent_at),
        "item_count": group[0].item_count,
    }


def _record_repeat(
    seen: set[tuple[str, str, str]],
    counts: dict[str, dict[str, int]],
    samples: dict[str, list[str]],
    *,
    sender: str,
    top_evidence_id: str,
    sample_evidence_id: str,
    kind_key: str,
) -> None:
    if not sender or sender == "system":
        return
    dedup_key = (sender, top_evidence_id, kind_key)
    if dedup_key in seen:
        return
    seen.add(dedup_key)
    entry = counts.setdefault(
        sender,
        {"forward_repeats": 0, "link_repeats": 0, "text_repeats": 0},
    )
    entry[f"{kind_key}_repeats"] += 1
    bucket = samples.setdefault(sender, [])
    if sample_evidence_id not in bucket and len(bucket) < _MAX_SAMPLE_EVIDENCE_IDS:
        bucket.append(sample_evidence_id)


class TextLinkDuplicateAnalyzer(Analyzer):
    """Exact text/link/forward duplicates with conservative normalization and URL rules."""

    analyzer_id = ANALYZER_ID
    version = "2"
    supported_message_types = frozenset()
    estimated_workload = 2
    cacheable = True

    def run(
        self,
        snapshot: Snapshot,
        context: AnalysisContext,
        cancellation: Cancellation,
        progress: ProgressReporter,
    ) -> AnalysisResult:
        config = _Config.from_context(context)
        by_kind = {
            "text": _new_kind_stats(),
            "link": _new_kind_stats(),
            "forward": _new_forward_stats(),
        }
        analyzed_evidence: set[str] = set()
        forward_occurrences: list[_ForwardOccurrence] = []
        forward_eligible = 0
        forward_analyzed = 0

        for message in snapshot.messages:
            cancellation.check()
            if message.kind != "chatrecord":
                continue
            fstats = by_kind["forward"]
            fstats["owners"] += 1
            if message.forward_truncated:
                fstats["truncated"] += 1
                continue
            if not message.forward_children:
                fstats["empty"] += 1
                continue
            forward_eligible += 1
            fstats["eligible"] += 1
            bundle_sig, reason = _forward_bundle_signature(
                message.forward_children,
                config.max_url_length,
            )
            if bundle_sig is None:
                fstats[reason or "unresolved_child"] += 1
                continue
            forward_analyzed += 1
            fstats["analyzed"] += 1
            analyzed_evidence.add(message.message_id)
            forward_occurrences.append(_ForwardOccurrence(
                evidence_id=message.message_id,
                bundle_signature=bundle_sig,
                item_count=len(message.forward_children),
                sender=message.sender_pseudonym,
                sent_at=message.sent_at,
            ))

        forward_groups: dict[str, list[_ForwardOccurrence]] = {}
        for occurrence in forward_occurrences:
            forward_groups.setdefault(occurrence.bundle_signature, []).append(occurrence)

        duplicate_forward_ids: set[str] = set()
        for group in forward_groups.values():
            if len(group) < 2:
                continue
            ordered = sorted(group, key=lambda item: (item.sent_at, item.evidence_id))
            duplicate_forward_ids.update(item.evidence_id for item in ordered[1:])

        owners, top_level_messages = _iter_owners(
            snapshot,
            skip_children_for=frozenset(duplicate_forward_ids),
        )
        text_occurrences: list[_TextOccurrence] = []
        link_occurrences: list[_LinkOccurrence] = []
        text_eligible = 0
        text_analyzed = 0
        text_blank = 0
        text_placeholder = 0
        link_eligible = 0
        link_analyzed = 0

        for index, owner in enumerate(owners):
            cancellation.check()
            if index % 64 == 0 and owners:
                progress(min(0.45, 0.45 * index / len(owners)), "scanning text, links and forwards")
            is_link = owner.link_meta is not None or owner.kind in ("link", "miniprogram")
            if is_link:
                stats = by_kind["link"]
                stats["owners"] += 1
                link_eligible += 1
                stats["eligible"] += 1
                link_meta = owner.link_meta
                canonical, host, reason = _canonicalize_url(
                    link_meta.url if link_meta is not None else "",
                    config.max_url_length,
                )
                if reason is not None:
                    stats[reason] += 1
                    continue
                assert canonical is not None and host is not None
                link_analyzed += 1
                stats["analyzed"] += 1
                analyzed_evidence.add(owner.evidence_id)
                link_occurrences.append(_LinkOccurrence(
                    evidence_id=owner.evidence_id,
                    canonical_url=canonical,
                    host=host,
                    title=_normalize_title(link_meta.title if link_meta is not None else ""),
                    sender=owner.sender,
                    sent_at=owner.sent_at,
                    top_evidence_id=owner.top_evidence_id,
                    top_sender=owner.top_sender,
                ))
                continue
            if owner.kind != "text":
                continue
            stats = by_kind["text"]
            stats["owners"] += 1
            text_eligible += 1
            stats["eligible"] += 1
            normalized = _normalize_text(owner.text)
            if not normalized:
                text_blank += 1
                stats["blank"] += 1
                continue
            if normalized in _PLACEHOLDER_TEXT:
                text_placeholder += 1
                stats["placeholder"] += 1
                continue
            text_analyzed += 1
            stats["analyzed"] += 1
            short_form = len(normalized) <= config.short_text_max_chars
            stats["short_occurrences" if short_form else "long_occurrences"] += 1
            analyzed_evidence.add(owner.evidence_id)
            text_occurrences.append(_TextOccurrence(
                evidence_id=owner.evidence_id,
                text=normalized,
                sender=owner.sender,
                sent_at=owner.sent_at,
                short_form=short_form,
                top_evidence_id=owner.top_evidence_id,
                top_sender=owner.top_sender,
            ))

        progress(0.55, "grouping text, links and forwards")
        text_groups: dict[str, list[_TextOccurrence]] = {}
        for occurrence in text_occurrences:
            text_groups.setdefault(occurrence.text, []).append(occurrence)
        link_groups: dict[str, list[_LinkOccurrence]] = {}
        for occurrence in link_occurrences:
            link_groups.setdefault(occurrence.canonical_url, []).append(occurrence)

        clusters: list[dict[str, Any]] = []
        short_phrase_clusters: list[dict[str, Any]] = []
        clusters_truncated = 0
        short_clusters_truncated = 0
        text_cluster_count = 0
        short_cluster_count = 0
        link_cluster_count = 0
        forward_cluster_count = 0
        text_duplicate_occurrences = 0
        short_duplicate_occurrences = 0
        link_duplicate_occurrences = 0
        forward_duplicate_occurrences = 0

        repeat_seen: set[tuple[str, str, str]] = set()
        repeat_counts: dict[str, dict[str, int]] = {}
        repeat_samples: dict[str, list[str]] = {}
        short_seen: set[tuple[str, str]] = set()
        short_counts: dict[str, int] = {}
        short_samples: dict[str, list[str]] = {}

        short_occurrences = sum(1 for item in text_occurrences if item.short_form)
        for text in sorted(text_groups, key=lambda value: _cluster_id("text", value, snapshot)):
            group = text_groups[text]
            if len(group) < 2:
                continue
            ordered_group = sorted(group, key=lambda item: (item.sent_at, item.evidence_id))
            short_form = ordered_group[0].short_form
            if short_form:
                short_cluster_count += 1
                short_duplicate_occurrences += len(ordered_group) - 1
                by_kind["text"]["short_clusters"] += 1
                by_kind["text"]["short_duplicate_occurrences"] += len(ordered_group) - 1
                for item in ordered_group[1:]:
                    if not item.top_sender or item.top_sender == "system":
                        continue
                    dedup = (item.top_sender, item.top_evidence_id)
                    if dedup not in short_seen:
                        short_seen.add(dedup)
                        short_counts[item.top_sender] = short_counts.get(item.top_sender, 0) + 1
                        bucket = short_samples.setdefault(item.top_sender, [])
                        if item.evidence_id not in bucket and len(bucket) < _MAX_SAMPLE_EVIDENCE_IDS:
                            bucket.append(item.evidence_id)
                if len(short_phrase_clusters) >= config.max_clusters:
                    short_clusters_truncated += 1
                    continue
                short_phrase_clusters.append(
                    _text_cluster(ordered_group, "short", snapshot, config.max_member_ids)
                )
            else:
                text_cluster_count += 1
                text_duplicate_occurrences += len(ordered_group) - 1
                by_kind["text"]["clusters"] += 1
                by_kind["text"]["duplicate_occurrences"] += len(ordered_group) - 1
                for item in ordered_group[1:]:
                    _record_repeat(
                        repeat_seen,
                        repeat_counts,
                        repeat_samples,
                        sender=item.top_sender,
                        top_evidence_id=item.top_evidence_id,
                        sample_evidence_id=item.evidence_id,
                        kind_key="text",
                    )
                if len(clusters) >= config.max_clusters:
                    clusters_truncated += 1
                    continue
                clusters.append(_text_cluster(ordered_group, "text", snapshot, config.max_member_ids))

        for canonical_url in sorted(link_groups):
            group = link_groups[canonical_url]
            if len(group) < 2:
                continue
            ordered_group = sorted(group, key=lambda item: (item.sent_at, item.evidence_id))
            link_cluster_count += 1
            link_duplicate_occurrences += len(ordered_group) - 1
            by_kind["link"]["clusters"] += 1
            by_kind["link"]["duplicate_occurrences"] += len(ordered_group) - 1
            for item in ordered_group[1:]:
                _record_repeat(
                    repeat_seen,
                    repeat_counts,
                    repeat_samples,
                    sender=item.top_sender,
                    top_evidence_id=item.top_evidence_id,
                    sample_evidence_id=item.evidence_id,
                    kind_key="link",
                )
            if len(clusters) >= config.max_clusters:
                clusters_truncated += 1
                continue
            clusters.append(_link_cluster(ordered_group, snapshot, config.max_member_ids))

        for bundle_sig in sorted(
            forward_groups,
            key=lambda value: _cluster_id("forward", value, snapshot),
        ):
            group = forward_groups[bundle_sig]
            if len(group) < 2:
                continue
            ordered_group = sorted(group, key=lambda item: (item.sent_at, item.evidence_id))
            forward_cluster_count += 1
            forward_duplicate_occurrences += len(ordered_group) - 1
            by_kind["forward"]["clusters"] += 1
            by_kind["forward"]["duplicate_occurrences"] += len(ordered_group) - 1
            for item in ordered_group[1:]:
                _record_repeat(
                    repeat_seen,
                    repeat_counts,
                    repeat_samples,
                    sender=item.sender,
                    top_evidence_id=item.evidence_id,
                    sample_evidence_id=item.evidence_id,
                    kind_key="forward",
                )
            if len(clusters) >= config.max_clusters:
                clusters_truncated += 1
                continue
            clusters.append(_forward_cluster(ordered_group, snapshot, config.max_member_ids))

        repeat_senders = [
            {
                "sender": sender,
                "forward_repeats": counts["forward_repeats"],
                "link_repeats": counts["link_repeats"],
                "text_repeats": counts["text_repeats"],
                "sample_evidence_ids": repeat_samples.get(sender, []),
            }
            for sender, counts in sorted(
                repeat_counts.items(),
                key=lambda item: (
                    -(
                        item[1]["forward_repeats"]
                        + item[1]["link_repeats"]
                        + item[1]["text_repeats"]
                    ),
                    item[0],
                ),
            )[:_MAX_REPEAT_SENDERS]
        ]
        short_phrase_repeat_senders = [
            {
                "sender": sender,
                "short_phrase_repeats": count,
                "sample_evidence_ids": short_samples.get(sender, []),
            }
            for sender, count in sorted(
                short_counts.items(),
                key=lambda item: (-item[1], item[0]),
            )[:_MAX_REPEAT_SENDERS]
        ]

        sorted_evidence = sorted(analyzed_evidence)
        evidence_truncated = len(sorted_evidence) > config.max_evidence_ids
        diagnostics: list[str] = []
        if clusters_truncated:
            diagnostics.append(f"clusters_truncated:{clusters_truncated}")
        if short_clusters_truncated:
            diagnostics.append(f"short_phrase_clusters_truncated:{short_clusters_truncated}")
        if evidence_truncated:
            diagnostics.append(f"evidence_ids_truncated:{len(sorted_evidence) - config.max_evidence_ids}")

        coverage = {
            "top_level_messages": top_level_messages,
            "owners_scanned": len(owners),
            "text_eligible": text_eligible,
            "text_analyzed": text_analyzed,
            "text_blank": text_blank,
            "text_placeholder": text_placeholder,
            "short_phrase_occurrences": short_occurrences,
            "short_phrase_clusters": short_cluster_count,
            "short_phrase_duplicate_occurrences": short_duplicate_occurrences,
            "text_clusters": text_cluster_count,
            "text_duplicate_occurrences": text_duplicate_occurrences,
            "link_eligible": link_eligible,
            "link_analyzed": link_analyzed,
            "link_missing_url": by_kind["link"]["missing_url"],
            "link_unsupported_scheme": by_kind["link"]["unsupported_scheme"],
            "link_userinfo": by_kind["link"]["userinfo"],
            "link_url_too_long": by_kind["link"]["url_too_long"],
            "link_invalid_url": by_kind["link"]["invalid_url"],
            "link_host_missing": by_kind["link"]["host_missing"],
            "link_clusters": link_cluster_count,
            "link_duplicate_occurrences": link_duplicate_occurrences,
            "forward_eligible": forward_eligible,
            "forward_analyzed": forward_analyzed,
            "forward_clusters": forward_cluster_count,
            "forward_duplicate_occurrences": forward_duplicate_occurrences,
            "confirmed_duplicate_occurrences": (
                text_duplicate_occurrences
                + link_duplicate_occurrences
                + forward_duplicate_occurrences
            ),
            "by_kind": by_kind,
            "clusters_returned": len(clusters),
            "clusters_truncated": clusters_truncated,
            "short_phrase_clusters_returned": len(short_phrase_clusters),
            "short_phrase_clusters_truncated": short_clusters_truncated,
            "evidence_ids_returned": min(len(sorted_evidence), config.max_evidence_ids),
            "evidence_ids_truncated": evidence_truncated,
        }
        output = {
            "analyzer": self.analyzer_id,
            "version": self.version,
            "config": {
                "normalization": "nfkc-whitespace-v1",
                "canonicalization": "tracking-params-v1",
                "forward_bundle": "ordered-child-digest-v1",
                "short_text_max_chars": config.short_text_max_chars,
                "max_url_length": config.max_url_length,
                "max_clusters": config.max_clusters,
                "max_member_ids": config.max_member_ids,
                "max_evidence_ids": config.max_evidence_ids,
            },
            "coverage": coverage,
            "clusters": clusters,
            "short_phrase_clusters": short_phrase_clusters,
            "repeat_senders": repeat_senders,
            "short_phrase_repeat_senders": short_phrase_repeat_senders,
            "candidates": [],
            "rejected": [],
        }
        progress(0.95, "finalizing text and link duplicates")
        return AnalysisResult(
            output=output,
            evidence_ids=tuple(sorted_evidence[:config.max_evidence_ids]),
            diagnostics=tuple(diagnostics),
        )


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()
