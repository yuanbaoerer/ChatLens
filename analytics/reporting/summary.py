"""CL-06 objective/roast summary with chunk+reduce and grounding checks."""
from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType
from typing import Any

from analytics.analyzer import Cancellation, ProgressReporter
from analytics.models import Snapshot
from analytics.prompts import (
    BANTER_PROMPT_VERSION,
    BANTER_SCHEMA,
    BANTER_STYLES,
    CHUNK_SCHEMA,
    FACT_SCHEMA,
    STYLE_SCHEMA,
    banter_prompt_hash,
    build_banter_messages,
    build_chunk_messages,
    build_fact_messages,
    build_style_messages,
    prompt_hashes,
    prompt_versions,
)
from analytics.privacy import REDACTION_VERSION
from analytics.providers.generation import (
    GenerationBudgetExceeded,
    GenerationConfigurationError,
    GenerationError,
    GenerationProvider,
    GenerationRequest,
    ProviderDisabled,
    TokenUsage,
)
from analytics.reporting.context import chunk_report_items, collect_report_items
from analytics.reporting.quotes import select_source_quotes

_ARABIC_NUMBER_RE = re.compile(
    r"-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
)
_QUOTE_RE = re.compile(
    r"[\"“”「」『』«»‚‛＂‹›〝〞﹁﹂﹃﹄＇]"
    r"|(?<![A-Za-z0-9])'(?!n['’]|em['’]|til['’]|cause\b|\d{2}[sS]\b)"
    r"(?:[^'\n]|'(?=[A-Za-z])){1,200}['’](?![A-Za-z0-9])"
    r"|(?<![A-Za-z0-9])‘[^\n]{1,200}['’](?![A-Za-z0-9])"
    r"|(?<![A-Za-z0-9])’[^\n]{1,200}’(?![A-Za-z0-9])"
    r"|(?<![A-Za-z0-9])‘[^\n]{1,200}‘(?![A-Za-z0-9])"
    r"|`[^`\n]{1,200}`"
)
_MAX_FACTS = 80
_PSEUDONYM_RE = re.compile(r"\bu_[0-9a-f]{12}\b")

_EN_NUMBER_UNITS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
}
_EN_NUMBER_TENS = {
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}
_EN_NUMBER_SCALES = {
    "hundred": 100,
    "thousand": 1_000,
    "million": 1_000_000,
    "billion": 1_000_000_000,
    "trillion": 1_000_000_000_000,
}
_EN_NUMBER_APPROX = {
    "dozen": 12,
    "dozens": 12,
    "hundreds": 100,
    "thousands": 1_000,
    "millions": 1_000_000,
    "billions": 1_000_000_000,
}
_EN_NUMBER_WORD = "|".join(
    sorted(
        {
            *_EN_NUMBER_UNITS,
            *_EN_NUMBER_TENS,
            *_EN_NUMBER_SCALES,
            *_EN_NUMBER_APPROX,
        },
        key=len,
        reverse=True,
    )
)
_EN_NUMBER_RE = re.compile(
    rf"(?<![A-Za-z])(?:{_EN_NUMBER_WORD})"
    rf"(?:(?:[-\s]+(?:and[-\s]+)?)(?:{_EN_NUMBER_WORD}))*(?![A-Za-z])",
    re.IGNORECASE,
)
_EN_NUMBER_SEPARATOR_RE = re.compile(r"[-\s]+")

_CJK_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CJK_UNITS = {
    "十": 10,
    "百": 100,
    "千": 1_000,
    "万": 10_000,
    "亿": 100_000_000,
}
_CJK_NUMBER_RE = re.compile(r"[零〇一二两三四五六七八九十百千万亿]+")
_CJK_FRACTION_RE = re.compile(r"[零〇一二两三四五六七八九十百千万亿]+分之[零〇一二两三四五六七八九十百千万亿]+")
_CJK_APPROX_SUFFIXES = (
    "几", "多", "余", "左右", "上下", "来", "以上", "以下", "以内", "出头", "开外",
)
_CJK_APPROX_PREFIXES = (
    "几", "数", "约", "近", "大约", "超过", "不足", "不到", "至少", "最多",
    "少于", "低于", "多于", "高于", "大概", "差不多",
)
_CJK_MEASURES = (
    "次", "条", "个", "人", "天", "年", "日", "周", "小时", "分钟", "秒", "张",
    "段", "句", "页", "篇", "份", "群", "批", "套", "岁", "元", "块", "斤",
    "公里", "米", "克", "分", "倍", "成", "种", "类", "项", "级", "折", "层",
    "届", "期", "轮", "场", "遍", "趟", "声", "步", "杯", "本", "只", "件", "台",
    "辆", "家", "所", "间", "幅", "则", "封", "笔", "枚", "座", "支", "根", "颗",
    "粒", "片", "组", "波", "对", "双", "匹", "朵", "位", "名", "首", "部",
    "集", "章",
)
_CJK_NUMERIC_PREFIXES = (
    "共", "有", "达", "为", "是", "到", "超", "约", "近", "大约", "至少", "最多",
    "不足", "不到", "超过", "剩余", "总共", "一共", "合计", "计", "仅", "只",
    "已", "至", "前",
)
_CJK_DATE_MASK_RE = re.compile(
    r"[零〇一二三四五六七八九]{4}年|"
    r"[零〇一二两三四五六七八九十百千万亿]+(?:月|日|号)"
)
_ARABIC_DATE_MASK_RE = re.compile(
    r"(?<!\d)(?:"
    r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}"
    r"(?:[T ]\d{1,2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?"
    r"|\d{4}年(?:\d{1,2}月)?(?:\d{1,2}[日号])?"
    r"|\d{1,2}月\d{1,2}[日号]"
    r"|\d{1,2}月"
    r"|\d{1,2}点(?:\d{1,2}分|钟|半|整|(?=[，,。；;：:！!？?、\n]|$))"
    r"|\d{1,2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}(?::?\d{2})?)?"
    r")"
)
_DECADE_RE = re.compile(
    r"(?<![A-Za-z0-9])'?\d{2}(?:s|年代)(?![A-Za-z0-9])|"
    r"(?<![A-Za-z0-9])\d{4}(?:s|年代)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_ARABIC_SCALE_RE = re.compile(
    r"-?(?:\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)([百千万亿]+)"
)
_ARABIC_SCALE_VALUES = {"百": 100, "千": 1_000, "万": 10_000, "亿": 100_000_000}

_EN_NON_NUMERIC_RE = re.compile(
    r"\bno one\b|\bone of\b|\bone another\b|\bone's\b",
    re.IGNORECASE,
)
_NUMBER_APPROX_PREFIXES = (
    "about", "around", "roughly", "approximately", "nearly", "over", "under",
    "more than", "less than", "at least", "at most", "fewer than", "up to",
    "no more than", "no less than", "约", "大约", "近", "接近", "超过", "不足",
    "不到", "至少", "最多", "少于", "低于", "多于", "高于", "大概", "差不多",
    "approx.", "~", "≈", "circa",
)
_NUMBER_APPROX_SUFFIXES = (
    "多", "余", "几", "左右", "上下", "以上", "以下", "以内", "出头", "开外",
    "不到", "or so", "plus", "-plus", "ish", "-ish", "something",
    "-something", "+", "odd", "-odd",
)
_CJK_NON_NUMERIC_RE = re.compile(
    r"一起|一共|一定|一般|一些|一直|一致|一切|一旦|一样|一边|一面|"
    r"一方面|一下|一会儿|一点|一心|一味|一概|一律|一贯|一连|一并|"
    r"一同|一向|一时|一经|一手|一体|一如|一番|万一|统一|唯一|"
    r"百分之|百分比|千分之|万分之|十分(?!钟)|进一步|第一|三明治|千万不要|"
    r"千万别|千万不能|一本正经|一声不吭|一步到位|一片混乱|一根筋|一波三折|一部分|一部份|一五一十|千千万万|万万千千"
)


class SummaryError(RuntimeError):
    """Base class for summary composition failures."""


class SummaryInputError(SummaryError):
    """Raised when summary configuration or input is invalid."""


class SummaryGroundingError(SummaryError):
    """Raised when generated output cites unknown evidence/facts or invents numbers."""


@dataclass(frozen=True)
class SummaryConfig:
    max_chunk_tokens: int = 1200
    max_chunks: int = 20
    max_messages_per_chunk: int = 200
    max_message_chars: int = 500
    overlap_messages: int = 1
    max_output_tokens: int = 800
    style_max_output_tokens: int = 500
    quote_limit: int = 5
    quote_max_chars: int = 160
    quote_min_chars: int = 2
    temperature: float = 0.2
    redact_terms: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name, value, minimum, maximum in (
            ("max_chunk_tokens", self.max_chunk_tokens, 64, 100_000),
            ("max_chunks", self.max_chunks, 1, 1000),
            ("max_messages_per_chunk", self.max_messages_per_chunk, 1, 1000),
            ("max_message_chars", self.max_message_chars, 1, 5000),
            ("overlap_messages", self.overlap_messages, 0, 10),
            ("max_output_tokens", self.max_output_tokens, 1, 100_000),
            ("style_max_output_tokens", self.style_max_output_tokens, 1, 100_000),
            ("quote_limit", self.quote_limit, 0, 50),
            ("quote_max_chars", self.quote_max_chars, 1, 2000),
            ("quote_min_chars", self.quote_min_chars, 1, 2000),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
                raise SummaryInputError(f"{name} must be between {minimum} and {maximum}")
        if (
            isinstance(self.temperature, bool)
            or not isinstance(self.temperature, (int, float))
            or not 0.0 <= float(self.temperature) <= 2.0
        ):
            raise SummaryInputError("temperature must be between 0 and 2")
        if self.overlap_messages >= self.max_messages_per_chunk:
            raise SummaryInputError("overlap_messages must be smaller than max_messages_per_chunk")
        if self.quote_min_chars > self.quote_max_chars:
            raise SummaryInputError("quote_min_chars must not exceed quote_max_chars")
        if isinstance(self.redact_terms, str) or not isinstance(self.redact_terms, Sequence):
            raise SummaryInputError("redact_terms must be a sequence of strings")
        cleaned_terms: list[str] = []
        for term in self.redact_terms:
            if not isinstance(term, str):
                raise SummaryInputError("redact_terms must contain only strings")
            stripped = term.strip()
            if not 2 <= len(stripped) <= 64:
                raise SummaryInputError("redact_terms entries must be 2..64 characters")
            if stripped not in cleaned_terms:
                cleaned_terms.append(stripped)
        if len(cleaned_terms) > 200:
            raise SummaryInputError("redact_terms must contain at most 200 entries")
        object.__setattr__(self, "redact_terms", tuple(cleaned_terms))


@dataclass(frozen=True)
class SummaryResult:
    objective: str
    roast: str
    topics: tuple[Mapping[str, Any], ...]
    claims: tuple[Mapping[str, Any], ...]
    facts: tuple[Mapping[str, Any], ...]
    evidence_ids: tuple[str, ...]
    chunk_summaries: tuple[Mapping[str, Any], ...]
    coverage: Mapping[str, Any]
    usage: TokenUsage
    diagnostics: tuple[str, ...]
    prompt_versions: Mapping[str, str]
    prompt_hashes: Mapping[str, str] = field(default_factory=dict)
    model_ids: tuple[str, ...] = ()
    quotes: tuple[Mapping[str, Any], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "topics", tuple(MappingProxyType(dict(item)) for item in self.topics))
        object.__setattr__(self, "quotes", tuple(MappingProxyType(dict(item)) for item in self.quotes))
        object.__setattr__(self, "claims", tuple(MappingProxyType(dict(item)) for item in self.claims))
        object.__setattr__(self, "facts", tuple(MappingProxyType(dict(item)) for item in self.facts))
        object.__setattr__(
            self,
            "chunk_summaries",
            tuple(MappingProxyType(dict(item)) for item in self.chunk_summaries),
        )
        object.__setattr__(self, "coverage", MappingProxyType(dict(self.coverage)))
        object.__setattr__(self, "prompt_versions", MappingProxyType(dict(self.prompt_versions)))
        object.__setattr__(self, "prompt_hashes", MappingProxyType(dict(self.prompt_hashes)))

    def to_dict(self) -> dict[str, Any]:
        return {
            "objective": self.objective,
            "roast": self.roast,
            "topics": [dict(item) for item in self.topics],
            "claims": [dict(item) for item in self.claims],
            "facts": [dict(item) for item in self.facts],
            "evidence_ids": list(self.evidence_ids),
            "chunk_summaries": [dict(item) for item in self.chunk_summaries],
            "coverage": dict(self.coverage),
            "usage": {
                "input_tokens": self.usage.input_tokens,
                "output_tokens": self.usage.output_tokens,
                "total_tokens": self.usage.total_tokens,
            },
            "diagnostics": list(self.diagnostics),
            "prompt_versions": dict(self.prompt_versions),
            "prompt_hashes": dict(self.prompt_hashes),
            "model_ids": list(self.model_ids),
            "quotes": [dict(item) for item in self.quotes],
        }


def _add_fact(facts: list[tuple[str, Any]], label: str, value: Any) -> None:
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, (int, float)):
        facts.append((label, value))
    elif isinstance(value, str) and value:
        facts.append((label, value))


def _flatten_facts(prefix: str, value: Any, facts: list[tuple[str, Any]]) -> None:
    if isinstance(value, Mapping):
        for key in sorted(value, key=str):
            _flatten_facts(f"{prefix}.{key}", value[key], facts)
        return
    _add_fact(facts, prefix, value)


def _flatten_scalar_facts(prefix: str, value: Mapping, facts: list[tuple[str, Any]]) -> None:
    for key in sorted(value, key=str):
        child = value[key]
        if not isinstance(child, (Mapping, list, tuple)):
            _add_fact(facts, f"{prefix}.{key}", child)


def extract_repeaters(
    analyzer_outputs: Mapping[str, Mapping[str, Any]] | None,
    *,
    limit: int = 20,
) -> tuple[dict[str, Any], ...]:
    """Aggregate bounded per-sender repeat counts across duplicate analyzers."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise SummaryInputError("limit must be an integer between 1 and 100")
    outputs = analyzer_outputs or {}
    by_sender: dict[str, dict[str, int]] = {}
    short_by_sender: dict[str, int] = {}
    samples_by_sender: dict[str, list[str]] = {}
    total_messages_by_sender: dict[str, int] = {}

    def ensure_sender(sender: Any) -> dict[str, int] | None:
        if not isinstance(sender, str) or not sender or sender == "system":
            return None
        return by_sender.setdefault(
            sender,
            {"media": 0, "forward": 0, "link": 0, "text": 0, "semantic": 0},
        )

    def add_samples(sender: str, raw_samples: Any) -> None:
        if not isinstance(raw_samples, Sequence) or isinstance(raw_samples, (str, bytes)):
            return
        bucket = samples_by_sender.setdefault(sender, [])
        for item in raw_samples:
            if isinstance(item, str) and item and item not in bucket and len(bucket) < 8:
                bucket.append(item)

    text_out = outputs.get("text.links.duplicates")
    dup_forward_top_ids: set[str] = set()
    if isinstance(text_out, Mapping):
        for cluster in text_out.get("clusters", ()):
            if not isinstance(cluster, Mapping) or cluster.get("content_kind") != "forward":
                continue
            rep_id = cluster.get("representative_evidence_id")
            members = cluster.get("member_evidence_ids", ())
            if isinstance(members, Sequence) and not isinstance(members, (str, bytes)):
                for member_id in members:
                    if isinstance(member_id, str) and member_id and member_id != rep_id:
                        dup_forward_top_ids.add(member_id)

    media_out = outputs.get("media.duplicates")
    if isinstance(media_out, Mapping):
        for entry in media_out.get("repeat_senders", ()):
            if not isinstance(entry, Mapping):
                continue
            counts = ensure_sender(entry.get("sender"))
            if counts is None:
                continue
            val = entry.get("media_repeats", 0)
            if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                top_ids = entry.get("top_evidence_ids")
                if (
                    dup_forward_top_ids
                    and isinstance(top_ids, Sequence)
                    and not isinstance(top_ids, (str, bytes))
                ):
                    overlap = sum(
                        1
                        for tid in top_ids
                        if isinstance(tid, str) and tid in dup_forward_top_ids
                    )
                    val = max(0, val - overlap)
                counts["media"] += val
            add_samples(entry["sender"], entry.get("sample_evidence_ids"))

    if isinstance(text_out, Mapping):
        for entry in text_out.get("repeat_senders", ()):
            if not isinstance(entry, Mapping):
                continue
            counts = ensure_sender(entry.get("sender"))
            if counts is None:
                continue
            for src_key, dst_key in (
                ("forward_repeats", "forward"),
                ("link_repeats", "link"),
                ("text_repeats", "text"),
            ):
                val = entry.get(src_key, 0)
                if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                    counts[dst_key] += val
            add_samples(entry["sender"], entry.get("sample_evidence_ids"))
        for entry in text_out.get("short_phrase_repeat_senders", ()):
            if not isinstance(entry, Mapping):
                continue
            sender = entry.get("sender")
            if not isinstance(sender, str) or not sender or sender == "system":
                continue
            val = entry.get("short_phrase_repeats", 0)
            if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                short_by_sender[sender] = short_by_sender.get(sender, 0) + val

    semantic_out = outputs.get("semantic.clustering")
    if isinstance(semantic_out, Mapping):
        for entry in semantic_out.get("repeat_senders", ()):
            if not isinstance(entry, Mapping):
                continue
            counts = ensure_sender(entry.get("sender"))
            if counts is None:
                continue
            val = entry.get("semantic_repeats", 0)
            if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                counts["semantic"] += val
            add_samples(entry["sender"], entry.get("sample_evidence_ids"))

    activity_out = outputs.get("activity.stats")
    if isinstance(activity_out, Mapping):
        activity_inner = activity_out.get("activity")
        if isinstance(activity_inner, Mapping):
            for entry in activity_inner.get("top_senders", ()):
                if not isinstance(entry, Mapping):
                    continue
                sender = entry.get("sender")
                count = entry.get("count")
                if isinstance(sender, str) and sender and isinstance(count, int) and not isinstance(count, bool):
                    total_messages_by_sender[sender] = count

    ranked_rows: list[tuple[int, int, str, dict[str, int]]] = []
    for sender, counts in by_sender.items():
        repeat_count = sum(counts.values())
        if repeat_count <= 0:
            continue
        ranked_rows.append((
            repeat_count,
            short_by_sender.get(sender, 0),
            sender,
            counts,
        ))
    ranked_rows.sort(key=lambda item: (-item[0], -item[1], item[2]))

    repeaters: list[dict[str, Any]] = []
    for rank, (repeat_count, short_repeats, sender, counts) in enumerate(ranked_rows[:limit], start=1):
        repeaters.append({
            "rank": rank,
            "sender_pseudonym": sender,
            "repeat_count": repeat_count,
            "total_messages": total_messages_by_sender.get(sender),
            "by_kind": dict(counts),
            "short_phrase_repeats": short_repeats,
            "sample_evidence_ids": list(samples_by_sender.get(sender, ())),
        })
    return tuple(repeaters)


def build_facts_from_records(
    snapshot_coverage: Mapping[str, Any],
    *,
    time_range_start: str | None,
    time_range_end: str | None,
    timezone_name: str,
    total_messages: int,
    analyzer_outputs: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[dict[str, Any], ...]:
    """Build deterministic numeric-only facts from coverage records and analyzer outputs."""
    entries: list[tuple[str, Any]] = []
    _add_fact(entries, "total_messages", total_messages)
    range_start = time_range_start or "open"
    range_end = time_range_end or "open"
    _add_fact(entries, "time_range", f"{range_start}..{range_end}")
    _add_fact(entries, "timezone", timezone_name)
    core_coverage = {
        key: snapshot_coverage[key]
        for key in ("total_top_level", "forward_child_count", "earliest_at", "latest_at")
        if key in snapshot_coverage
    }
    _flatten_facts("snapshot_coverage", core_coverage, entries)

    analyzers: list[tuple[str, Mapping[str, Any]]] = []
    for analyzer_id in sorted(analyzer_outputs or {}):
        output = analyzer_outputs[analyzer_id]
        coverage = output.get("coverage") if isinstance(output, Mapping) else None
        if isinstance(coverage, Mapping):
            analyzers.append((analyzer_id, coverage))
    # Analyzer metrics (including duplicate counts) outrank detailed kind/date
    # breakdowns so the fact cap cannot silently remove the summary's core facts.
    for analyzer_id, coverage in analyzers:
        _flatten_scalar_facts(f"{analyzer_id}.coverage", coverage, entries)
    for rep in extract_repeaters(analyzer_outputs, limit=20):
        rank = rep["rank"]
        _add_fact(entries, f"repeater.{rank}.rank", rank)
        _add_fact(entries, f"repeater.{rank}.repeat_count", rep["repeat_count"])
        if rep["total_messages"] is not None:
            _add_fact(entries, f"repeater.{rank}.total_messages", rep["total_messages"])
        for kind_key in ("media", "forward", "link", "text", "semantic"):
            val = rep["by_kind"][kind_key]
            if val > 0:
                _add_fact(entries, f"repeater.{rank}.{kind_key}_repeats", val)
        if rep["short_phrase_repeats"] > 0:
            _add_fact(entries, f"repeater.{rank}.short_phrase_repeats", rep["short_phrase_repeats"])
    for analyzer_id, coverage in analyzers:
        for key in sorted(coverage, key=str):
            child = coverage[key]
            if isinstance(child, Mapping):
                _flatten_facts(f"{analyzer_id}.coverage.{key}", child, entries)
    _flatten_facts("snapshot_coverage.by_kind", snapshot_coverage.get("by_kind", {}), entries)
    _flatten_facts(
        "snapshot_coverage.media_by_kind",
        snapshot_coverage.get("media_by_kind", {}),
        entries,
    )
    _flatten_facts(
        "snapshot_coverage.dates_by_kind",
        snapshot_coverage.get("dates_by_kind", {}),
        entries,
    )
    _flatten_facts(
        "snapshot_coverage.media_dates_by_kind",
        snapshot_coverage.get("media_dates_by_kind", {}),
        entries,
    )

    omitted = max(0, len(entries) - _MAX_FACTS)
    facts: list[dict[str, Any]] = []
    for index, (label, value) in enumerate(entries[:_MAX_FACTS], start=1):
        facts.append({
            "id": f"F{index}",
            "label": label,
            "value": value,
            "text": f"{label} = {value}",
        })
    if omitted:
        facts.append({
            "id": f"F{len(facts) + 1}",
            "label": "facts_truncated",
            "value": omitted,
            "text": f"facts_truncated = {omitted}",
        })
    return tuple(facts)


def build_facts(
    snapshot: Snapshot,
    analyzer_outputs: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[dict[str, Any], ...]:
    """Build deterministic, numeric-only facts used to ground generated text."""
    return build_facts_from_records(
        snapshot.coverage.to_dict(),
        time_range_start=snapshot.time_range.start.isoformat() if snapshot.time_range.start else None,
        time_range_end=snapshot.time_range.end.isoformat() if snapshot.time_range.end else None,
        timezone_name=snapshot.timezone,
        total_messages=len(snapshot.messages),
        analyzer_outputs=analyzer_outputs,
    )


def _allowed_numbers(facts: Sequence[Mapping[str, Any]]) -> set[Decimal]:
    """Return numeric fact values, never digits embedded in dates or labels."""
    allowed: set[Decimal] = set()
    for fact in facts:
        value = fact.get("value")
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            allowed.add(Decimal(value))
        elif isinstance(value, float) and math.isfinite(value):
            allowed.add(Decimal(str(value)))
    return allowed


def _parse_english_number(value: str) -> tuple[Decimal, bool]:
    words = [
        word
        for word in _EN_NUMBER_SEPARATOR_RE.split(value.lower())
        if word and word != "and"
    ]
    total = 0
    current = 0
    approximate = False
    for word in words:
        if word in _EN_NUMBER_UNITS:
            current += _EN_NUMBER_UNITS[word]
        elif word in _EN_NUMBER_TENS:
            current += _EN_NUMBER_TENS[word]
        elif word in _EN_NUMBER_SCALES:
            scale = _EN_NUMBER_SCALES[word]
            if scale >= 1_000:
                total += max(current, 1) * scale
                current = 0
            else:
                current = max(current, 1) * scale
        elif word in _EN_NUMBER_APPROX:
            approximate = True
            scale = _EN_NUMBER_APPROX[word]
            if scale >= 1_000:
                total += max(current, 1) * scale
                current = 0
            else:
                current = max(current, 1) * scale
    return Decimal(total + current), approximate


def _parse_cjk_number(value: str) -> Decimal:
    total = 0
    section = 0
    number = 0
    for char in value:
        if char in _CJK_DIGITS:
            number = _CJK_DIGITS[char]
        elif char in _CJK_UNITS:
            unit = _CJK_UNITS[char]
            if unit >= 10_000:
                section += number
                total += (section or 1) * unit
                section = 0
                number = 0
            else:
                section += (number or 1) * unit
                number = 0
    return Decimal(total + section + number)


def _has_approx_context(
    text: str,
    start: int,
    end: int,
    *,
    include_cjk_prefixes: bool = False,
) -> bool:
    prefix = text[:start].lower().rstrip()
    suffix = text[end:].lower().lstrip()
    prefixes = _NUMBER_APPROX_PREFIXES
    if include_cjk_prefixes:
        prefixes = (*prefixes, *_CJK_APPROX_PREFIXES)
    for marker in prefixes:
        if marker == "近" and prefix.endswith("最近"):
            continue
        if marker.isascii() and any(char.isalpha() for char in marker):
            if re.search(rf"(?<![A-Za-z]){re.escape(marker)}$", prefix):
                return True
        elif prefix.endswith(marker):
            return True
    for marker in (*_NUMBER_APPROX_SUFFIXES, *_CJK_APPROX_SUFFIXES):
        if suffix.startswith(marker):
            return True
    return False


def _cjk_value_is_approx(value: str) -> bool:
    if re.search(r"[零〇一二两三四五六七八九]{2,}[百千万亿]", value):
        return True
    return len(value) > 1 and not any(unit in value for unit in _CJK_UNITS)


def _cjk_is_contextual(text: str, start: int, end: int) -> bool:
    prefix = text[:start].rstrip()
    tail = text[end:]
    if prefix.endswith("第"):
        return False
    value = text[start:end]
    if len(value) >= 2 and any(unit in value for unit in _CJK_UNITS):
        return True
    if tail.startswith(_CJK_MEASURES):
        return True
    if any(prefix.endswith(marker) for marker in _CJK_NUMERIC_PREFIXES):
        return True
    stripped_tail = tail.lstrip()
    return not prefix and (
        not stripped_tail or stripped_tail[0] in "，,。；;：:！!？?、\n"
    )


def _number_mentions(text: str) -> list[tuple[Decimal, bool]]:
    mentions: list[tuple[Decimal, bool]] = []
    for match in _CJK_FRACTION_RE.finditer(text):
        if not match.group().startswith("百分之"):
            mentions.append((Decimal(0), True))
    arabic_masked = _ARABIC_DATE_MASK_RE.sub(
        lambda match: " " * len(match.group()), text
    )
    arabic_masked = _DECADE_RE.sub(
        lambda match: " " * len(match.group()), arabic_masked
    )
    for match in _ARABIC_SCALE_RE.finditer(arabic_masked):
        raw = match.group()
        scale = match.group(1)
        value = Decimal(raw[:-len(scale)].replace(",", ""))
        for char in scale:
            value *= _ARABIC_SCALE_VALUES[char]
        mentions.append((
            value,
            _has_approx_context(text, match.start(), match.end()),
        ))
    arabic_masked = _ARABIC_SCALE_RE.sub(
        lambda match: " " * len(match.group()), arabic_masked
    )
    for match in _ARABIC_NUMBER_RE.finditer(arabic_masked):
        mentions.append((
            Decimal(match.group().replace(",", "")),
            _has_approx_context(text, match.start(), match.end()),
        ))

    english_masked = _EN_NON_NUMERIC_RE.sub(
        lambda match: " " * len(match.group()), text
    )
    for match in _EN_NUMBER_RE.finditer(english_masked):
        value, approximate = _parse_english_number(match.group())
        mentions.append((
            value,
            approximate or _has_approx_context(text, match.start(), match.end()),
        ))

    cjk_masked = _CJK_NON_NUMERIC_RE.sub(
        lambda match: " " * len(match.group()), text
    )
    cjk_masked = _CJK_DATE_MASK_RE.sub(
        lambda match: " " * len(match.group()), cjk_masked
    )
    cjk_masked = _ARABIC_SCALE_RE.sub(
        lambda match: " " * len(match.group()), cjk_masked
    )
    for match in _CJK_NUMBER_RE.finditer(cjk_masked):
        value = match.group()
        approximate = _cjk_value_is_approx(value) or _has_approx_context(
            text,
            match.start(),
            match.end(),
            include_cjk_prefixes=True,
        )
        prefix = text[:match.start()].rstrip()
        if not approximate and prefix.endswith("上") and value[0] in "百千万亿":
            approximate = True
        if not approximate and not _cjk_is_contextual(cjk_masked, match.start(), match.end()):
            continue
        mentions.append((_parse_cjk_number(value), approximate))
    return mentions


def _date_components(token: str) -> tuple[int | None, int | None, int | None] | None:
    iso = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[T ].*)?", token)
    cjk = re.fullmatch(r"(\d{4})年(\d{1,2})月(\d{1,2})[日号]", token)
    month_day = re.fullmatch(r"(\d{1,2})月(\d{1,2})[日号]", token)
    year_month = re.fullmatch(r"(\d{4})年(\d{1,2})月", token)
    month = re.fullmatch(r"(\d{1,2})月", token)
    year = re.fullmatch(r"(\d{4})年", token)
    if iso or cjk:
        match = iso or cjk
        return (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    if month_day:
        return (None, int(month_day.group(1)), int(month_day.group(2)))
    if year_month:
        return (int(year_month.group(1)), int(year_month.group(2)), None)
    if month:
        return (None, int(month.group(1)), None)
    if year:
        return (int(year.group(1)), None, None)
    return None


def _time_components(token: str) -> tuple[int, int, int | None, int | None] | None:
    match = re.search(r"(?:^|[T ])(\d{1,2}):(\d{2})(?::(\d{2}))?", token)
    if match is None:
        return None
    seconds = int(match.group(3)) if match.group(3) is not None else None
    offset_match = re.search(r"(Z|[+-]\d{2}(?::?\d{2})?)$", token)
    offset: int | None = None
    if offset_match:
        raw = offset_match.group(1)
        if raw == "Z":
            offset = 0
        else:
            sign = 1 if raw[0] == "+" else -1
            digits = raw[1:].replace(":", "")
            hours = int(digits[:2])
            minutes = int(digits[2:]) if len(digits) > 2 else 0
            offset = sign * (hours * 60 + minutes)
    return int(match.group(1)), int(match.group(2)), seconds, offset


def _date_matches(generated: str, allowed: str) -> bool:
    generated_date = _date_components(generated)
    allowed_date = _date_components(allowed)
    generated_time = _time_components(generated)
    allowed_time = _time_components(allowed)
    if generated_date is None:
        if generated_time is None:
            return generated == allowed
        if allowed_time is None:
            return False
    elif allowed_date is not None:
        for generated_part, allowed_part in zip(generated_date, allowed_date):
            if generated_part is not None and generated_part != allowed_part:
                return False
    else:
        return False
    if generated_time is not None:
        if allowed_time is None:
            return False
        for generated_part, allowed_part in zip(generated_time[:3], allowed_time[:3]):
            if generated_part is not None and generated_part != allowed_part:
                return False
        if generated_time[3] is not None and generated_time[3] != allowed_time[3]:
            return False
    return True


def _date_variants(token: str) -> set[str]:
    variants = {token}
    iso = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[T ].*)?", token)
    cjk = re.fullmatch(r"(\d{4})年(\d{1,2})月(\d{1,2})[日号]", token)
    month_day = re.fullmatch(r"(\d{1,2})月(\d{1,2})[日号]", token)
    year_month = re.fullmatch(r"(\d{4})年(\d{1,2})月", token)
    month = re.fullmatch(r"(\d{1,2})月", token)
    year = re.fullmatch(r"(\d{4})年", token)
    if iso:
        year_value, month_value, day_value = iso.groups()
    elif cjk:
        year_value, month_value, day_value = cjk.groups()
    elif month_day:
        year_value = None
        month_value, day_value = month_day.groups()
    elif year_month:
        year_value, month_value = year_month.groups()
        day_value = None
    elif month:
        year_value = None
        month_value = month.group(1)
        day_value = None
    elif year:
        year_value = year.group(1)
        month_value = None
        day_value = None
    else:
        return variants
    month_num = int(month_value) if month_value else None
    day_num = int(day_value) if day_value else None
    if month_num and day_num:
        variants.update({f"{month_num}月{day_num}日", f"{month_num}月{day_num}号"})
        if year_value:
            variants.update({
                f"{year_value}-{month_num:02d}-{day_num:02d}",
                f"{year_value}年{month_num}月{day_num}日",
                f"{year_value}年{month_num}月{day_num}号",
            })
    elif year_value and month_num:
        variants.add(f"{year_value}年{month_num}月")
    elif month_num:
        variants.add(f"{month_num}月")
    elif year_value:
        variants.add(f"{year_value}年")
    return variants


def _allowed_dates(facts: Sequence[Mapping[str, Any]]) -> set[str]:
    dates: set[str] = set()
    for fact in facts:
        for value in (fact.get("value"), fact.get("text")):
            if not isinstance(value, str):
                continue
            for pattern in (_ARABIC_DATE_MASK_RE, _CJK_DATE_MASK_RE):
                for match in pattern.finditer(value):
                    dates.update(_date_variants(match.group()))
    return dates


def _assert_numbers(
    text: str,
    allowed: set[Decimal],
    field_name: str,
    allowed_dates: set[str] | None = None,
) -> None:
    if _QUOTE_RE.search(text):
        raise SummaryGroundingError(f"{field_name} contains a quote; CL-06 does not support quotes")
    if allowed_dates is not None:
        for pattern in (_ARABIC_DATE_MASK_RE, _CJK_DATE_MASK_RE):
            for match in pattern.finditer(text):
                if not any(
                    _date_matches(match.group(), allowed)
                    for allowed in allowed_dates
                ):
                    raise SummaryGroundingError(
                        f"{field_name} contains an ungrounded date or time"
                    )
    for value, approximate in _number_mentions(text):
        if approximate or value not in allowed:
            raise SummaryGroundingError(f"{field_name} contains an unsupported number")


def _validate_evidence(ids: Any, allowed: set[str], field_name: str) -> None:
    if not isinstance(ids, list) or not ids:
        raise SummaryGroundingError(f"{field_name} must contain evidence IDs")
    for evidence_id in ids:
        if not isinstance(evidence_id, str) or evidence_id not in allowed:
            raise SummaryGroundingError(f"{field_name} contains an unknown evidence ID")


def _add_usage(total: TokenUsage, usage: TokenUsage) -> TokenUsage:
    return TokenUsage(
        total.input_tokens + usage.input_tokens,
        total.output_tokens + usage.output_tokens,
    )


class SummaryComposer:
    """Compose a bounded, grounded objective/roast summary from a snapshot."""

    def __init__(self, provider: GenerationProvider, config: SummaryConfig | None = None) -> None:
        if not hasattr(provider, "generate"):
            raise SummaryInputError("provider must implement generate")
        self.provider = provider
        self.config = config or SummaryConfig()

    def compose(
        self,
        snapshot: Snapshot,
        analyzer_outputs: Mapping[str, Mapping[str, Any]] | None = None,
        *,
        cancellation: Cancellation | None = None,
        include_style: bool = True,
        progress: ProgressReporter | None = None,
    ) -> SummaryResult:
        facts = build_facts(snapshot, analyzer_outputs)
        allowed_numbers = _allowed_numbers(facts)
        allowed_dates = _allowed_dates(facts)
        items, payload_coverage = self._collect_items(snapshot)
        duplicate_ids = self._duplicate_evidence_ids(analyzer_outputs, snapshot=snapshot)
        kept_items = [
            item for item in items
            if item["evidence_id"] not in duplicate_ids
        ]
        deduplicated = len(items) - len(kept_items)
        items = kept_items
        if not items:
            fact_truncated = next(
                (fact["value"] for fact in facts if fact["label"] == "facts_truncated"),
                0,
            )
            diagnostics = [
                "empty_snapshot" if not snapshot.messages else "no_summary_content",
            ]
            if fact_truncated:
                diagnostics.append(f"facts_truncated:{fact_truncated}")
            return SummaryResult(
                objective="所选时间范围内没有可分析的消息。",
                roast="",
                topics=(),
                claims=(),
                facts=facts,
                evidence_ids=(),
                chunk_summaries=(),
                coverage={
                    **payload_coverage,
                    "messages_available": 0,
                    "messages_included": 0,
                    "messages_truncated": 0,
                    "chunks_processed": 0,
                    "chunks_failed": 0,
                    "chunks_truncated": False,
                    "oversized_chunks": 0,
                    "redaction": REDACTION_VERSION,
                    "analyzer_outputs": sorted(analyzer_outputs or {}),
                    "prompt_versions": prompt_versions(),
                    "provider_calls": 0,
                    "quotes_available": 0,
                    "quotes_selected": 0,
                    "quotes_truncated": 0,
                },
                usage=TokenUsage(),
                diagnostics=tuple(diagnostics),
                prompt_versions=prompt_versions(),
                prompt_hashes=prompt_hashes(),
                quotes=(),
            )

        chunks, chunk_coverage = self._chunk_items(items)
        usage = TokenUsage()
        model_ids: list[str] = []
        chunk_summaries: list[dict[str, Any]] = []
        summarized_evidence: set[str] = set()
        total_chunks = len(chunks)
        failed_chunks = 0
        chunk_failure_diagnostics: list[str] = []
        last_chunk_error: GenerationError | None = None
        for index, chunk in enumerate(chunks, start=1):
            if cancellation is not None:
                cancellation.check()
            if progress is not None:
                progress(
                    0.20 + 0.55 * ((index - 1) / total_chunks),
                    f"summarizing chunk {index}/{total_chunks}",
                )
            try:
                response = self.provider.generate(GenerationRequest(
                    messages=build_chunk_messages(facts, chunk),
                    response_schema=CHUNK_SCHEMA,
                    max_output_tokens=self.config.max_output_tokens,
                    temperature=self.config.temperature,
                    metadata={"stage": "chunk", "prompt_version": prompt_versions()["chunk"]},
                ), cancellation)
                usage = _add_usage(usage, response.usage)
                model_ids.append(response.model_id)
                allowed_evidence = self._chunk_evidence_ids(chunk)
                _validate_evidence(response.output.get("evidence_ids"), allowed_evidence, "chunk evidence")
                _assert_numbers(
                    response.output["summary"],
                    allowed_numbers,
                    f"chunk {index} summary",
                    allowed_dates=allowed_dates,
                )
                summarized_evidence.update(response.output["evidence_ids"])
                chunk_summaries.append({
                    "summary": response.output["summary"],
                    "evidence_ids": list(response.output["evidence_ids"]),
                })
            except GenerationError as error:
                if (
                    total_chunks == 1
                    or isinstance(
                        error,
                        (GenerationConfigurationError, ProviderDisabled, GenerationBudgetExceeded),
                    )
                ):
                    raise
                failed_chunks += 1
                last_chunk_error = error
                chunk_failure_diagnostics.append(f"chunk_failed:{index}:{type(error).__name__}")
            if progress is not None:
                progress(
                    0.20 + 0.55 * (index / total_chunks),
                    f"summarizing chunk {index}/{total_chunks}",
                )

        if not chunk_summaries and last_chunk_error is not None:
            raise last_chunk_error

        if cancellation is not None:
            cancellation.check()
        if progress is not None:
            progress(0.80, "reducing summary facts")
        fact_response = self.provider.generate(GenerationRequest(
            messages=build_fact_messages(facts, chunk_summaries),
            response_schema=FACT_SCHEMA,
            max_output_tokens=self.config.max_output_tokens,
            temperature=self.config.temperature,
            metadata={"stage": "facts", "prompt_version": prompt_versions()["fact"]},
        ), cancellation)
        usage = _add_usage(usage, fact_response.usage)
        model_ids.append(fact_response.model_id)
        fact_sheet = dict(fact_response.output)
        self._validate_fact_sheet(fact_sheet, summarized_evidence, facts)
        quote_ids: list[str] = []
        for item in fact_sheet.get("topics", ()):
            quote_ids.extend(item.get("evidence_ids", ()))
        for item in fact_sheet.get("claims", ()):
            quote_ids.extend(item.get("evidence_ids", ()))
        quotes = select_source_quotes(
            snapshot,
            quote_ids,
            max_quotes=self.config.quote_limit,
            max_chars=self.config.quote_max_chars,
            min_chars=self.config.quote_min_chars,
        )
        quotes_available = len(set(quote_ids))
        quotes_truncated = max(0, quotes_available - len(quotes))

        roast = ""
        if include_style:
            if progress is not None:
                progress(0.90, "rendering roast style")
            roast, style_usage, style_model = self.render_roast(
                facts, fact_sheet, cancellation=cancellation
            )
            usage = _add_usage(usage, style_usage)
            model_ids.append(style_model)
        diagnostics: list[str] = []
        if chunk_coverage["messages_truncated"]:
            diagnostics.append(f"messages_truncated:{chunk_coverage['messages_truncated']}")
        if chunk_coverage["chunks_truncated"]:
            diagnostics.append("chunks_truncated")
        if chunk_coverage["oversized_chunks"]:
            diagnostics.append(f"oversized_chunks:{chunk_coverage['oversized_chunks']}")
        if payload_coverage["messages_payload_truncated"]:
            diagnostics.append(
                f"messages_payload_truncated:{payload_coverage['messages_payload_truncated']}"
            )
        if payload_coverage["forward_truncated"]:
            diagnostics.append(f"forward_truncated:{payload_coverage['forward_truncated']}")
        if payload_coverage["replies_truncated"]:
            diagnostics.append(f"replies_truncated:{payload_coverage['replies_truncated']}")
        fact_truncated = next(
            (fact["value"] for fact in facts if fact["label"] == "facts_truncated"),
            0,
        )
        if fact_truncated:
            diagnostics.append(f"facts_truncated:{fact_truncated}")
        if quotes_truncated:
            diagnostics.append(f"quotes_truncated:{quotes_truncated}")
        if failed_chunks:
            diagnostics.extend(chunk_failure_diagnostics)
            diagnostics.append(f"partial_chunk_failures:{failed_chunks}/{total_chunks}")
        if not include_style:
            diagnostics.append("style_skipped")
        evidence_ids = sorted({
            evidence_id
            for item in fact_sheet.get("topics", [])
            for evidence_id in item.get("evidence_ids", [])
        } | {
            evidence_id
            for item in fact_sheet.get("claims", [])
            for evidence_id in item.get("evidence_ids", [])
        })
        coverage = {
            **payload_coverage,
            **chunk_coverage,
            "chunks_failed": failed_chunks,
            "messages_deduplicated": deduplicated,
            "redaction": REDACTION_VERSION,
            "analyzer_outputs": sorted(analyzer_outputs or {}),
            "prompt_versions": prompt_versions(),
            "provider_calls": len(chunks) + 1 + (1 if include_style else 0),
            "quotes_available": quotes_available,
            "quotes_selected": len(quotes),
            "quotes_truncated": quotes_truncated,
        }
        return SummaryResult(
            objective=fact_sheet["objective"],
            roast=roast,
            topics=tuple(fact_sheet["topics"]),
            claims=tuple(fact_sheet["claims"]),
            facts=facts,
            evidence_ids=tuple(evidence_ids),
            chunk_summaries=tuple(chunk_summaries),
            coverage=coverage,
            usage=usage,
            diagnostics=tuple(diagnostics),
            prompt_versions=prompt_versions(),
            prompt_hashes=prompt_hashes(),
            model_ids=tuple(dict.fromkeys(model_ids)),
            quotes=tuple(quote.to_dict() for quote in quotes),
        )

    def regenerate_roast(
        self,
        result: SummaryResult,
        *,
        cancellation: Cancellation | None = None,
    ) -> tuple[str, TokenUsage, str]:
        """Regenerate style from a stored summary without rerunning detectors."""
        if not isinstance(result, SummaryResult):
            raise SummaryInputError("result must be a SummaryResult")
        fact_sheet = {
            "objective": result.objective,
            "topics": [dict(item) for item in result.topics],
            "claims": [dict(item) for item in result.claims],
        }
        return self.render_roast(result.facts, fact_sheet, cancellation=cancellation)

    def render_roast(
        self,
        facts: Sequence[Mapping[str, Any]],
        fact_sheet: Mapping[str, Any],
        *,
        cancellation: Cancellation | None = None,
    ) -> tuple[str, TokenUsage, str]:
        if cancellation is not None:
            cancellation.check()
        response = self.provider.generate(GenerationRequest(
            messages=build_style_messages(facts, fact_sheet),
            response_schema=STYLE_SCHEMA,
            max_output_tokens=self.config.style_max_output_tokens,
            temperature=self.config.temperature,
            metadata={"stage": "style", "prompt_version": prompt_versions()["style"]},
        ), cancellation)
        roast = response.output["roast"]
        _assert_numbers(
            roast,
            _allowed_numbers(facts),
            "roast",
            allowed_dates=_allowed_dates(facts),
        )
        return roast, response.usage, response.model_id

    def render_banter(
        self,
        facts: Sequence[Mapping[str, Any]],
        context_payload: Mapping[str, Any],
        *,
        style: str = "playful",
        target_sender: str | None = None,
        cancellation: Cancellation | None = None,
    ) -> dict[str, Any]:
        """Generate grounded multi-style banter for the group or one repeater."""
        if style not in BANTER_STYLES:
            raise SummaryInputError(f"unsupported banter style: {style}")
        if target_sender is not None and (not isinstance(target_sender, str) or not target_sender.strip()):
            raise SummaryInputError("target_sender must be a non-empty string or None")
        if cancellation is not None:
            cancellation.check()
        response = self.provider.generate(GenerationRequest(
            messages=build_banter_messages(
                facts,
                context_payload,
                style=style,
                target_sender=target_sender,
            ),
            response_schema=BANTER_SCHEMA,
            max_output_tokens=self.config.style_max_output_tokens,
            temperature=self.config.temperature,
            metadata={
                "stage": "banter",
                "style": style,
                "prompt_version": BANTER_PROMPT_VERSION,
            },
        ), cancellation)
        banter_text = response.output["banter"]
        _assert_numbers(
            banter_text,
            _allowed_numbers(facts),
            "banter",
            allowed_dates=_allowed_dates(facts),
        )
        allowed_pseudonyms = {target_sender} if target_sender is not None else set()
        for token in _PSEUDONYM_RE.findall(banter_text):
            if token not in allowed_pseudonyms:
                raise SummaryGroundingError(
                    "banter cited an unrequested or unknown member pseudonym"
                )
        target_key = f"member:{target_sender}" if target_sender is not None else "group"
        return {
            "key": f"{target_key}:{style}",
            "style": style,
            "style_label": BANTER_STYLES[style]["label"],
            "target_type": "member" if target_sender is not None else "group",
            "target_sender": target_sender,
            "text": banter_text,
            "model_id": response.model_id,
            "prompt_version": BANTER_PROMPT_VERSION,
            "prompt_hash": banter_prompt_hash(style),
            "usage": {
                "input_tokens": response.usage.input_tokens,
                "output_tokens": response.usage.output_tokens,
                "total_tokens": response.usage.total_tokens,
            },
        }

    @staticmethod
    def _duplicate_evidence_ids(
        analyzer_outputs: Mapping[str, Mapping[str, Any]] | None,
        snapshot: Snapshot | None = None,
    ) -> set[str]:
        duplicate_ids: set[str] = set()
        representatives: set[str] = set()
        duplicate_forward_parents: set[str] = set()
        for output in (analyzer_outputs or {}).values():
            for key in ("clusters", "short_phrase_clusters"):
                clusters = output.get(key) if isinstance(output, Mapping) else None
                if not isinstance(clusters, list):
                    continue
                for cluster in clusters:
                    if not isinstance(cluster, Mapping):
                        continue
                    if cluster.get("relation") != "exact_duplicate":
                        continue
                    representative = cluster.get("representative_evidence_id")
                    if isinstance(representative, str):
                        representatives.add(representative)
                    members = cluster.get("member_evidence_ids", [])
                    if not isinstance(members, list):
                        continue
                    is_forward = cluster.get("content_kind") == "forward"
                    for member in members:
                        if isinstance(member, str) and member != representative:
                            duplicate_ids.add(member)
                            if is_forward:
                                duplicate_forward_parents.add(member)
        if snapshot is not None and duplicate_forward_parents:
            for message in snapshot.messages:
                if message.message_id not in duplicate_forward_parents:
                    continue
                stack = list(message.forward_children)
                while stack:
                    child = stack.pop()
                    duplicate_ids.add(child.child_id)
                    stack.extend(child.forward_children)
        return duplicate_ids - representatives

    def _collect_items(
        self,
        snapshot: Snapshot,
    ) -> tuple[list[dict[str, Any]], dict[str, int]]:
        return collect_report_items(
            snapshot,
            max_message_chars=self.config.max_message_chars,
            redact_terms=self.config.redact_terms,
        )

    @staticmethod
    def _chunk_evidence_ids(chunk: Sequence[Mapping[str, Any]]) -> set[str]:
        evidence: set[str] = set()
        for item in chunk:
            evidence_id = item.get("evidence_id")
            if isinstance(evidence_id, str):
                evidence.add(evidence_id)
            reply = item.get("reply_to")
            if isinstance(reply, Mapping):
                target = reply.get("target_evidence_id")
                if isinstance(target, str):
                    evidence.add(target)
        return evidence

    def _chunk_items(
        self,
        items: Sequence[Mapping[str, Any]],
    ) -> tuple[list[list[Mapping[str, Any]]], dict[str, Any]]:
        return chunk_report_items(
            items,
            max_chunk_tokens=self.config.max_chunk_tokens,
            max_chunks=self.config.max_chunks,
            max_messages_per_chunk=self.config.max_messages_per_chunk,
            overlap_messages=self.config.overlap_messages,
        )

    def _validate_fact_sheet(
        self,
        fact_sheet: Mapping[str, Any],
        allowed_evidence: set[str],
        facts: Sequence[Mapping[str, Any]],
    ) -> None:
        fact_by_id = {str(fact["id"]): fact for fact in facts}
        allowed_numbers = _allowed_numbers(facts)
        allowed_dates = _allowed_dates(facts)
        _assert_numbers(
            fact_sheet["objective"],
            allowed_numbers,
            "objective",
            allowed_dates=allowed_dates,
        )
        for topic in fact_sheet["topics"]:
            _validate_evidence(topic.get("evidence_ids"), allowed_evidence, "topic evidence")
            _assert_numbers(
                topic["label"],
                allowed_numbers,
                "topic label",
                allowed_dates=allowed_dates,
            )
        for claim in fact_sheet["claims"]:
            _validate_evidence(claim.get("evidence_ids"), allowed_evidence, "claim evidence")
            fact_ids = claim.get("fact_ids")
            if not isinstance(fact_ids, list) or not fact_ids or any(
                not isinstance(fact_id, str) or fact_id not in fact_by_id
                for fact_id in fact_ids
            ):
                raise SummaryGroundingError("claim contains an unknown fact ID")
            claim_numbers = _allowed_numbers([fact_by_id[fact_id] for fact_id in fact_ids])
            _assert_numbers(
                claim["text"],
                claim_numbers,
                "claim text",
                allowed_dates=_allowed_dates(
                    [fact_by_id[fact_id] for fact_id in fact_ids]
                ),
            )
