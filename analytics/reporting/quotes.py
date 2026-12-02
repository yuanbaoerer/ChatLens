"""Exact, bounded source quotes selected from local evidence.

Quotes are never model-authored: the composer picks an evidence ID and copies a
contiguous substring from the immutable snapshot. Export redaction may mask the
text later, but the stored quote remains verbatim for local drill-down.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timezone
from typing import Any

from analytics.models import Snapshot

MAX_QUOTES = 50
MAX_QUOTE_CHARS = 2000

_PLACEHOLDER_TEXT = frozenset({
    "[图片]", "[表情]", "[动画表情]", "[链接]", "[视频]", "[语音]", "[文件]",
    "[位置]", "[名片]", "[红包]", "[转账]", "[小程序]", "[聊天记录]", "[音乐]",
})
_SENTENCE_ENDINGS = "。！？!?；;…\n"


@dataclass(frozen=True)
class SourceQuote:
    """One verbatim excerpt copied from a snapshot message or forward child."""

    evidence_id: str
    text: str
    sender_pseudonym: str
    sent_at: str
    kind: str
    truncated: bool

    def __post_init__(self) -> None:
        for name in ("evidence_id", "text", "sender_pseudonym", "sent_at", "kind"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} must be a non-empty string")

    def to_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "text": self.text,
            "sender_pseudonym": self.sender_pseudonym,
            "sent_at": self.sent_at,
            "kind": self.kind,
            "truncated": self.truncated,
        }


def _bounded_int(name: str, value: Any, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer between {minimum} and {maximum}")
    return value


def _evidence_index(snapshot: Snapshot) -> dict[str, tuple[str, str, str, Any]]:
    index: dict[str, tuple[str, str, str, Any]] = {}
    for message in snapshot.messages:
        stack = [(
            message.message_id,
            message.kind,
            message.text,
            message.sender_pseudonym,
            message.sent_at,
            message.forward_children,
        )]
        while stack:
            evidence_id, kind, text, sender, sent_at, children = stack.pop()
            if evidence_id in index:
                raise ValueError(f"duplicate evidence ID in snapshot: {evidence_id}")
            index[evidence_id] = (kind, text, sender, sent_at)
            for child in reversed(children):
                stack.append((
                    child.child_id,
                    child.kind,
                    child.text,
                    child.sender_pseudonym,
                    child.sent_at or sent_at,
                    child.forward_children,
                ))
    return index


def _excerpt(text: str, max_chars: int, min_chars: int) -> tuple[str, bool] | None:
    source = text.strip()
    if len(source) < min_chars:
        return None
    if len(source) <= max_chars:
        return source, False
    window = source[:max_chars]
    cut = max(window.rfind(character) for character in _SENTENCE_ENDINGS)
    if cut + 1 >= min_chars:
        window = window[: cut + 1]
    excerpt = window.rstrip()
    if len(excerpt) < min_chars:
        return None
    return excerpt, True


def select_source_quotes(
    snapshot: Snapshot,
    evidence_ids: Iterable[str],
    *,
    max_quotes: int = 5,
    max_chars: int = 160,
    min_chars: int = 2,
) -> tuple[SourceQuote, ...]:
    """Select verbatim excerpts in caller-supplied evidence order.

    Unknown, non-text, placeholder, duplicate and too-short candidates are
    skipped. Every returned ``text`` is a contiguous substring of the source
    message; truncation only cuts the end.
    """
    if not isinstance(snapshot, Snapshot):
        raise TypeError("snapshot must be a Snapshot")
    max_quotes = _bounded_int("max_quotes", max_quotes, 0, MAX_QUOTES)
    max_chars = _bounded_int("max_chars", max_chars, 1, MAX_QUOTE_CHARS)
    min_chars = _bounded_int("min_chars", min_chars, 1, max_chars)
    if isinstance(evidence_ids, (str, bytes)):
        raise TypeError("evidence_ids must be an iterable of strings")
    ordered: list[str] = []
    seen_ids: set[str] = set()
    for evidence_id in evidence_ids:
        if not isinstance(evidence_id, str) or not evidence_id:
            raise ValueError("evidence_ids must contain non-empty strings")
        if evidence_id not in seen_ids:
            seen_ids.add(evidence_id)
            ordered.append(evidence_id)
    if not max_quotes:
        return ()

    index = _evidence_index(snapshot)
    quotes: list[SourceQuote] = []
    seen_text: set[str] = set()
    for evidence_id in ordered:
        item = index.get(evidence_id)
        if item is None:
            continue
        kind, text, sender, sent_at = item
        if kind != "text" or not isinstance(text, str):
            continue
        if text.strip() in _PLACEHOLDER_TEXT:
            continue
        excerpt = _excerpt(text, max_chars, min_chars)
        if excerpt is None:
            continue
        quote_text, truncated = excerpt
        if quote_text in seen_text:
            continue
        seen_text.add(quote_text)
        quotes.append(SourceQuote(
            evidence_id=evidence_id,
            text=quote_text,
            sender_pseudonym=sender,
            sent_at=sent_at.astimezone(timezone.utc).isoformat(),
            kind=kind,
            truncated=truncated,
        ))
        if len(quotes) >= max_quotes:
            break
    return tuple(quotes)
