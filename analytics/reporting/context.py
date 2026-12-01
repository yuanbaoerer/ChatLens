"""Bounded, redacted report context shared by summaries and topic analysis."""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from analytics.models import Snapshot
from analytics.privacy import redact_text
from analytics.providers.generation import estimate_tokens


def collect_report_items(
    snapshot: Snapshot,
    *,
    max_message_chars: int,
    redact_terms: Sequence[str],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Flatten top-level and forward-child content into bounded, redacted items."""
    items: list[dict[str, Any]] = []
    coverage = {
        "messages_payload_truncated": 0,
        "forward_truncated": 0,
        "replies_truncated": 0,
    }
    known_evidence = {message.message_id for message in snapshot.messages}
    pending = [
        child
        for message in snapshot.messages
        for child in message.forward_children
    ]
    while pending:
        child = pending.pop()
        known_evidence.add(child.child_id)
        pending.extend(child.forward_children)

    def render_text(text: str) -> tuple[str, bool]:
        rendered = redact_text(
            text,
            max_chars=max_message_chars + 1,
            terms=redact_terms,
        )
        truncated = len(rendered) > max_message_chars
        return rendered[:max_message_chars], truncated

    def render_reply(reply: Any | None) -> tuple[dict[str, Any] | None, bool]:
        if reply is None:
            return None, False
        text, truncated = render_text(reply.text_excerpt)
        payload: dict[str, Any] = {
            "sender": reply.sender_pseudonym,
            "kind": reply.kind,
            "text": text,
        }
        if reply.target_message_id in known_evidence:
            payload["target_evidence_id"] = reply.target_message_id
        if truncated:
            payload["truncated"] = True
        return payload, truncated

    def add(
        evidence_id: str,
        text: str,
        sender: str,
        sent_at: datetime,
        kind: str,
        *,
        has_link: bool,
        has_media: bool,
        reply_to: Any | None = None,
        forward_truncated: bool = False,
    ) -> None:
        rendered_text, text_truncated = render_text(text)
        reply_payload, reply_truncated = render_reply(reply_to)
        if text_truncated or reply_truncated:
            coverage["messages_payload_truncated"] += 1
        if reply_truncated:
            coverage["replies_truncated"] += 1
        if forward_truncated:
            coverage["forward_truncated"] += 1
        markers = []
        if has_link:
            markers.append("[链接]")
        if has_media:
            markers.append("[媒体]")
        rendered = " ".join(part for part in (rendered_text, *markers) if part)
        if not rendered and reply_payload is None:
            return
        item: dict[str, Any] = {
            "evidence_id": evidence_id,
            "sent_at": sent_at.astimezone(timezone.utc).isoformat(),
            "sender": sender,
            "kind": kind,
            "text": rendered,
        }
        if reply_payload is not None:
            item["reply_to"] = reply_payload
        if text_truncated:
            item["text_truncated"] = True
        if reply_truncated:
            item["reply_truncated"] = True
        if forward_truncated:
            item["forward_truncated"] = True
        items.append(item)

    def visit_child(child, fallback_sent_at: datetime) -> None:
        sent_at = child.sent_at or fallback_sent_at
        add(
            child.child_id,
            child.text,
            child.sender_pseudonym,
            sent_at,
            child.kind,
            has_link=child.link_meta is not None,
            has_media=bool(child.media_refs),
            reply_to=child.reply_to,
            forward_truncated=child.truncated,
        )
        for nested in child.forward_children:
            visit_child(nested, sent_at)

    for message in snapshot.messages:
        forward_only_parent = (
            message.kind == "chatrecord"
            and bool(message.forward_children)
            and message.link_meta is None
            and not message.media_refs
            and message.reply_to is None
        )
        if forward_only_parent and message.forward_truncated:
            coverage["forward_truncated"] += 1
        if not forward_only_parent:
            add(
                message.message_id,
                message.text,
                message.sender_pseudonym,
                message.sent_at,
                message.kind,
                has_link=message.link_meta is not None,
                has_media=bool(message.media_refs),
                reply_to=message.reply_to,
                forward_truncated=message.forward_truncated,
            )
        for child in message.forward_children:
            visit_child(child, message.sent_at)
    return items, coverage


def chunk_evidence_ids(chunk: Sequence[Mapping[str, Any]]) -> set[str]:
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


def chunk_report_items(
    items: Sequence[Mapping[str, Any]],
    *,
    max_chunk_tokens: int,
    max_chunks: int,
    max_messages_per_chunk: int,
    overlap_messages: int,
) -> tuple[list[list[Mapping[str, Any]]], dict[str, Any]]:
    """Chunk items by token/message budget and sample evenly when capped."""
    available_chunks: list[list[Mapping[str, Any]]] = []
    oversized_chunks = 0
    start = 0
    while start < len(items):
        chunk: list[Mapping[str, Any]] = []
        tokens = 0
        index = start
        while index < len(items) and len(chunk) < max_messages_per_chunk:
            item = items[index]
            item_tokens = max(1, estimate_tokens(json.dumps(item, ensure_ascii=False)))
            if chunk and tokens + item_tokens > max_chunk_tokens:
                break
            chunk.append(item)
            tokens += item_tokens
            index += 1
        if not chunk:
            chunk = [items[start]]
            index = start + 1
        if len(chunk) == 1 and tokens > max_chunk_tokens:
            oversized_chunks += 1
        available_chunks.append(chunk)
        if index >= len(items):
            break
        start = max(start + 1, index - overlap_messages)

    if len(available_chunks) <= max_chunks:
        chunks = available_chunks
    elif max_chunks == 1:
        chunks = [available_chunks[len(available_chunks) // 2]]
    else:
        # Sample evenly across the full time span instead of always taking
        # an earliest-message prefix; the first/last chunks stay visible.
        last = len(available_chunks) - 1
        indexes = {
            round(index * last / (max_chunks - 1))
            for index in range(max_chunks)
        }
        chunks = [available_chunks[index] for index in sorted(indexes)]
    included: set[str] = set()
    for chunk in chunks:
        included.update(item["evidence_id"] for item in chunk)
    coverage = {
        "messages_available": len(items),
        "messages_included": len(included),
        "messages_truncated": len(items) - len(included),
        "chunks_available": len(available_chunks),
        "chunks_processed": len(chunks),
        "chunks_truncated": len(chunks) < len(available_chunks),
        "oversized_chunks": oversized_chunks,
        "overlap_messages": overlap_messages,
        "max_chunks": max_chunks,
        "max_chunk_tokens": max_chunk_tokens,
    }
    return chunks, coverage
