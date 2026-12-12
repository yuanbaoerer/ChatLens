"""Redacted, self-contained HTML and JSON report export for ChatLens."""
from __future__ import annotations

import base64
import copy
import html
import io
import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from PIL import Image
from core.themes import ACCENT_IDS
from analytics.privacy import REDACTION_VERSION, ensure_private_file, redact_text, resolve_safe_path
from analytics.reporting.poster import render_report_poster_png
from analytics.reporting.report import AnalysisReport

_PSEUDONYM_RE = re.compile(r"\bu_[0-9a-f]{12}\b")


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _safe_http_url(url: Any) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    text = url.strip()
    if any(ord(ch) < 32 for ch in text):
        return None
    try:
        parsed = urlsplit(text)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    return text


def _pct(value: float | None) -> str:
    if value is None:
        return "N/A"
    return f"{value * 100:.1f}%"


def _redact_quotes(quotes: Any, selected: ExportOptions) -> None:
    if not isinstance(quotes, (list, tuple)):
        return
    for quote in quotes:
        if not isinstance(quote, dict) or not isinstance(quote.get("text"), str):
            continue
        original = quote["text"]
        quote["text"] = redact_text(
            original,
            max_chars=2000,
            terms=selected.redact_terms,
        )
        quote["text_redacted"] = quote["text"] != original


def _strip_member_pseudonyms(quotes: Any, selected: ExportOptions) -> None:
    """Apply the member-pseudonym policy independently of text redaction."""
    if selected.include_member_pseudonyms or not isinstance(quotes, (list, tuple)):
        return
    for quote in quotes:
        if isinstance(quote, dict):
            quote.pop("sender_pseudonym", None)


@dataclass(frozen=True)
class ExportOptions:
    """Explicit privacy and formatting controls for report export."""

    redact: bool = True
    include_member_pseudonyms: bool = False
    include_raw_images: bool = False
    include_canonical_urls: bool = False
    include_group_identity: bool = False
    redact_terms: tuple[str, ...] = ()
    title: str | None = None
    theme_mode: str = "light"
    accent: str = "violet"
    banter_key: str | None = None

    def __post_init__(self) -> None:
        for name in (
            "redact",
            "include_member_pseudonyms",
            "include_raw_images",
            "include_canonical_urls",
            "include_group_identity",
        ):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be a boolean")
        if isinstance(self.redact_terms, str) or not isinstance(self.redact_terms, Sequence):
            raise ValueError("redact_terms must be a sequence of strings")
        cleaned: list[str] = []
        for term in self.redact_terms:
            if not isinstance(term, str):
                raise ValueError("redact_terms must contain strings")
            stripped = term.strip()
            if not 2 <= len(stripped) <= 64:
                raise ValueError("redact_terms entries must be 2..64 characters")
            if stripped not in cleaned:
                cleaned.append(stripped)
        if len(cleaned) > 200:
            raise ValueError("redact_terms must contain at most 200 entries")
        object.__setattr__(self, "redact_terms", tuple(cleaned))
        if self.title is not None:
            if not isinstance(self.title, str) or not self.title.strip():
                raise ValueError("title must be a non-empty string or None")
            object.__setattr__(self, "title", self.title.strip()[:120])
        if self.theme_mode not in ("light", "dark"):
            raise ValueError("theme_mode must be 'light' or 'dark'")
        if self.accent not in ACCENT_IDS:
            raise ValueError("accent must be a supported theme accent")
        if self.banter_key is not None:
            if not isinstance(self.banter_key, str) or not self.banter_key.strip():
                raise ValueError("banter_key must be a non-empty string or None")
            object.__setattr__(self, "banter_key", self.banter_key.strip())


@dataclass(frozen=True)
class RedactionPreview:
    """User-facing preview shown before exporting or sharing a report."""

    format: str
    destination: str
    redact: bool
    included_sections: tuple[str, ...]
    excluded_data: tuple[str, ...]
    warnings: tuple[str, ...]
    estimated_bytes: int
    preview_data_url: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "destination": self.destination,
            "redact": self.redact,
            "included_sections": list(self.included_sections),
            "excluded_data": list(self.excluded_data),
            "warnings": list(self.warnings),
            "estimated_bytes": self.estimated_bytes,
            "preview_data_url": self.preview_data_url,
        }


def _export_policy(report: AnalysisReport, options: ExportOptions) -> tuple[tuple[str, ...], tuple[str, ...]]:
    excluded = ["raw_sender_ids"]
    if options.redact:
        excluded.insert(0, "raw_message_text")
    if not options.include_member_pseudonyms:
        excluded.append("member_pseudonyms")
    if not options.include_raw_images:
        excluded.append("raw_images")
    if not options.include_canonical_urls:
        excluded.append("canonical_urls")
    if not options.include_group_identity:
        excluded.append("group_identity")
    warnings = ["pseudonymization_is_not_anonymization_review_before_sharing"]
    if not options.redact:
        warnings.append("unredacted_export_selected")
    if options.include_member_pseudonyms:
        warnings.append("member_pseudonyms_included")
    if options.include_raw_images:
        warnings.append("raw_image_paths_included")
    if options.include_canonical_urls:
        warnings.append("canonical_urls_included")
    if options.include_group_identity:
        warnings.append("group_identity_included")
    if report.run_status in ("partial", "failed", "cancelled", "interrupted"):
        warnings.append("partial_or_incomplete_report")
    return tuple(excluded), tuple(warnings)


def sanitize_report_for_export(
    report: AnalysisReport,
    options: ExportOptions | None = None,
) -> dict[str, Any]:
    """Return a deep-copied, policy-sanitized report payload safe for export."""
    if not isinstance(report, AnalysisReport):
        raise TypeError("report must be an AnalysisReport")
    selected = options or ExportOptions()
    if not isinstance(selected, ExportOptions):
        raise TypeError("options must be ExportOptions or None")

    payload = copy.deepcopy(report.to_dict())
    excluded, warnings = _export_policy(report, selected)

    if not selected.include_group_identity:
        payload["group_id"] = "[群聊ID]"
        payload["group_name"] = "[群聊]"
    elif selected.redact and isinstance(payload.get("group_name"), str):
        payload["group_name"] = redact_text(
            payload["group_name"],
            max_chars=120,
            terms=selected.redact_terms,
        )

    if not selected.include_member_pseudonyms:
        pseudo_map: dict[str, str] = {}

        def mask_sender(raw: Any) -> str | None:
            if not isinstance(raw, str) or not raw:
                return None
            masked = pseudo_map.get(raw)
            if masked is None:
                masked = f"member_#{len(pseudo_map) + 1}"
                pseudo_map[raw] = masked
            return masked

        activity = payload.get("activity")
        if isinstance(activity, dict):
            inner = activity.get("activity")
            if isinstance(inner, dict) and isinstance(inner.get("top_senders"), list):
                inner["top_senders"] = [
                    {
                        "sender": mask_sender(item.get("sender")) or f"member_#{idx + 1}",
                        "count": item.get("count", 0),
                    }
                    for idx, item in enumerate(inner["top_senders"])
                    if isinstance(item, dict)
                ]
        for repeater in payload.get("repeaters", ()):
            if isinstance(repeater, dict):
                masked_rep = mask_sender(repeater.get("sender_pseudonym"))
                if masked_rep is not None:
                    repeater["sender_pseudonym"] = masked_rep
        banter_block = payload.get("banter")
        if isinstance(banter_block, dict) and isinstance(banter_block.get("entries"), dict):
            for entry in banter_block["entries"].values():
                if isinstance(entry, dict) and entry.get("target_sender"):
                    masked_target = mask_sender(entry.get("target_sender"))
                    if masked_target is not None:
                        entry["target_sender"] = masked_target
        member_focus = payload.get("member_focus")
        if isinstance(member_focus, dict):
            if isinstance(member_focus.get("selected_senders"), list):
                member_focus["selected_senders"] = [
                    mask_sender(item) or item
                    for item in member_focus["selected_senders"]
                    if isinstance(item, str)
                ]
            for item in member_focus.get("members", ()):
                if isinstance(item, dict):
                    masked_member = mask_sender(item.get("sender_pseudonym"))
                    if masked_member is not None:
                        item["sender_pseudonym"] = masked_member
            for pair in member_focus.get("pairwise_overlap", ()):
                if isinstance(pair, dict):
                    masked_left = mask_sender(pair.get("left_sender"))
                    masked_right = mask_sender(pair.get("right_sender"))
                    if masked_left is not None:
                        pair["left_sender"] = masked_left
                    if masked_right is not None:
                        pair["right_sender"] = masked_right
            for cluster in member_focus.get("clusters", ()):
                if isinstance(cluster, dict) and isinstance(cluster.get("selected_senders"), list):
                    cluster["selected_senders"] = [
                        mask_sender(item) or item
                        for item in cluster["selected_senders"]
                        if isinstance(item, str)
                    ]

        def mask_text(text: str) -> str:
            value = text
            if pseudo_map:
                known = sorted(pseudo_map, key=len, reverse=True)
                pattern = re.compile(
                    r"(?<![A-Za-z0-9_])(?:" + "|".join(re.escape(k) for k in known) + r")(?![A-Za-z0-9_])"
                )
                value = pattern.sub(lambda match: pseudo_map[match.group(0)], value)
            return _PSEUDONYM_RE.sub(lambda match: mask_sender(match.group(0)) or "member", value)

        narrative_block = payload.get("narrative")
        if isinstance(narrative_block, dict):
            for key in ("objective", "roast"):
                if isinstance(narrative_block.get(key), str):
                    narrative_block[key] = mask_text(narrative_block[key])
            for claim in narrative_block.get("claims", ()):
                if isinstance(claim, dict) and isinstance(claim.get("text"), str):
                    claim["text"] = mask_text(claim["text"])
            for topic in narrative_block.get("topics", ()):
                if isinstance(topic, dict):
                    for key in ("label", "summary"):
                        if isinstance(topic.get(key), str):
                            topic[key] = mask_text(topic[key])
        topics_block = payload.get("topics")
        if isinstance(topics_block, dict):
            for topic in topics_block.get("topics", ()):
                if isinstance(topic, dict):
                    for key in ("label", "summary"):
                        if isinstance(topic.get(key), str):
                            topic[key] = mask_text(topic[key])
        if isinstance(banter_block, dict) and isinstance(banter_block.get("entries"), dict):
            for entry in banter_block["entries"].values():
                if isinstance(entry, dict) and isinstance(entry.get("text"), str):
                    entry["text"] = mask_text(entry["text"])

    if not selected.include_raw_images:
        for meme in payload.get("memes", ()):
            if isinstance(meme, dict):
                meme["thumbnail_relative_path"] = None
        clusters = payload.get("duplicate_clusters")
        if isinstance(clusters, dict):
            for media_cluster in clusters.get("media", ()):
                if isinstance(media_cluster, dict):
                    media_cluster["thumbnail_relative_path"] = None

    banter = payload.get("banter")
    if isinstance(banter, dict) and isinstance(banter.get("entries"), dict):
        if selected.banter_key is not None and selected.banter_key in banter["entries"]:
            banter["active_key"] = selected.banter_key

    narrative = payload.get("narrative")
    if not selected.include_canonical_urls:
        clusters = payload.get("duplicate_clusters", {})
        if isinstance(clusters, dict):
            for link in clusters.get("links", ()):
                if isinstance(link, dict):
                    link["canonical_url"] = "[链接]"
                    link["host"] = "[域名]"
        member_focus = payload.get("member_focus")
        if isinstance(member_focus, dict):
            for cluster in member_focus.get("clusters", ()):
                if isinstance(cluster, dict) and cluster.get("kind") == "link":
                    cluster["extra_label"] = "[链接]"
    if selected.redact:
        if isinstance(narrative, dict):
            for key in ("objective", "roast"):
                if isinstance(narrative.get(key), str):
                    narrative[key] = redact_text(
                        narrative[key],
                        max_chars=4000,
                        terms=selected.redact_terms,
                    )
            for claim in narrative.get("claims", ()):
                if isinstance(claim, dict) and isinstance(claim.get("text"), str):
                    claim["text"] = redact_text(
                        claim["text"],
                        max_chars=1000,
                        terms=selected.redact_terms,
                    )
            for topic in narrative.get("topics", ()):
                if isinstance(topic, dict):
                    for key in ("label", "summary"):
                        if isinstance(topic.get(key), str):
                            topic[key] = redact_text(
                                topic[key],
                                max_chars=500,
                                terms=selected.redact_terms,
                            )
            _redact_quotes(narrative.get("quotes"), selected)
        _redact_quotes(payload.get("selected_quotes"), selected)
        if isinstance(banter, dict) and isinstance(banter.get("entries"), dict):
            for entry in banter["entries"].values():
                if isinstance(entry, dict) and isinstance(entry.get("text"), str):
                    entry["text"] = redact_text(
                        entry["text"],
                        max_chars=2000,
                        terms=selected.redact_terms,
                    )
        topics = payload.get("topics")
        if isinstance(topics, dict):
            for topic in topics.get("topics", ()):
                if isinstance(topic, dict) and isinstance(topic.get("label"), str):
                    topic["label"] = redact_text(
                        topic["label"],
                        max_chars=120,
                        terms=selected.redact_terms,
                    )
    if isinstance(narrative, dict):
        _strip_member_pseudonyms(narrative.get("quotes"), selected)
    _strip_member_pseudonyms(payload.get("selected_quotes"), selected)

    payload["export_metadata"] = {
        "redacted": selected.redact,
        "redaction_version": REDACTION_VERSION if selected.redact else None,
        "include_member_pseudonyms": selected.include_member_pseudonyms,
        "include_raw_images": selected.include_raw_images,
        "include_canonical_urls": selected.include_canonical_urls,
        "include_group_identity": selected.include_group_identity,
        "excluded_data": list(excluded),
        "warnings": list(warnings),
    }
    return payload


def export_report_json(
    report: AnalysisReport,
    options: ExportOptions | None = None,
) -> str:
    """Serialize a sanitized report to deterministic formatted JSON."""
    payload = sanitize_report_for_export(report, options)
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)


def export_report_png(
    report: AnalysisReport,
    options: ExportOptions | None = None,
) -> bytes:
    """Render a sanitized report into an HD PNG summary poster."""
    selected = options or ExportOptions()
    payload = sanitize_report_for_export(report, selected)
    return render_report_poster_png(
        payload,
        title=selected.title,
        theme_mode=selected.theme_mode,
        accent=selected.accent,
    )


def export_report_html(
    report: AnalysisReport,
    options: ExportOptions | None = None,
) -> str:
    """Render a self-contained, strictly escaped HTML report with zero external assets."""
    selected = options or ExportOptions()
    payload = sanitize_report_for_export(report, selected)
    title = selected.title or f"ChatLens Report — {payload.get('group_name') or payload['group_id']}"
    cov = payload["coverage"]
    rep = payload["repetition"]
    overall = rep["overall"]
    sep = rep["separate_counts"]
    sections = payload["sections"]
    export_meta = payload["export_metadata"]

    type_rows = []
    for key in ("media", "text", "link", "forward", "semantic"):
        item = rep["by_type"].get(key)
        if not item:
            continue
        type_rows.append(
            "<tr>"
            f"<td>{_esc(item['kind'])}</td>"
            f"<td>{_esc(item['eligible'])}</td>"
            f"<td>{_esc(item['analyzed'])}</td>"
            f"<td>{_esc(item['unresolved'])}</td>"
            f"<td>{_esc(_pct(item['coverage_ratio']))}</td>"
            f"<td>{_esc(item['confirmed_duplicate_occurrences'])}</td>"
            f"<td>{_esc(_pct(item['duplicate_rate']))}</td>"
            f"<td>{_esc(item['clusters'])}</td>"
            "</tr>"
        )
    if not type_rows:
        type_rows.append('<tr><td colspan="8">No repetition detector outputs available.</td></tr>')

    meme_rows = []
    for meme in payload["memes"][:30]:
        meme_rows.append(
            "<tr>"
            f"<td><code>{_esc(meme['cluster_id'])}</code></td>"
            f"<td>{_esc(meme['relation'])}</td>"
            f"<td>{_esc(', '.join(meme.get('media_kinds', ())))}</td>"
            f"<td>{_esc(meme['reuse_frequency'])}</td>"
            f"<td>{_esc(meme['duplicate_occurrences'])}</td>"
            f"<td>{_esc(meme['unique_sender_count'])}</td>"
            f"<td>{_esc(meme['first_seen'] or '')}</td>"
            f"<td>{_esc(meme['last_seen'] or '')}</td>"
            "</tr>"
        )
    if not meme_rows:
        meme_rows.append('<tr><td colspan="8">No repeated memes detected.</td></tr>')

    link_rows = []
    for link in payload["duplicate_clusters"].get("links", ())[:30]:
        raw_url = link.get("canonical_url")
        safe_url = _safe_http_url(raw_url) if selected.include_canonical_urls else None
        if safe_url is not None:
            url_cell = f'<a href="{_esc(safe_url)}" rel="noopener noreferrer"><code>{_esc(safe_url)}</code></a>'
        else:
            url_cell = f"<code>{_esc(raw_url)}</code>"
        link_rows.append(
            "<tr>"
            f"<td><code>{_esc(link.get('cluster_id'))}</code></td>"
            f"<td>{url_cell}</td>"
            f"<td>{_esc(link.get('occurrence_count'))}</td>"
            f"<td>{_esc(link.get('unique_sender_count'))}</td>"
            f"<td>{_esc(link.get('title_variant_count'))}</td>"
            "</tr>"
        )
    if not link_rows:
        link_rows.append('<tr><td colspan="5">No duplicate links detected.</td></tr>')

    forward_rows = []
    for fwd in payload["duplicate_clusters"].get("forwards", ())[:30]:
        forward_rows.append(
            "<tr>"
            f"<td><code>{_esc(fwd.get('cluster_id'))}</code></td>"
            f"<td>{_esc(fwd.get('item_count'))}</td>"
            f"<td>{_esc(fwd.get('occurrence_count'))}</td>"
            f"<td>{_esc(fwd.get('unique_sender_count'))}</td>"
            f"<td>{_esc(fwd.get('first_seen') or '')}</td>"
            f"<td>{_esc(fwd.get('last_seen') or '')}</td>"
            "</tr>"
        )
    if not forward_rows:
        forward_rows.append('<tr><td colspan="6">No duplicate merged forward bundles detected.</td></tr>')

    repeater_rows = []
    for rep_item in payload.get("repeaters", ())[:20]:
        by_kind = rep_item.get("by_kind", {})
        repeater_rows.append(
            "<tr>"
            f"<td>#{_esc(rep_item.get('rank'))}</td>"
            f"<td><code>{_esc(rep_item.get('sender_pseudonym'))}</code></td>"
            f"<td><strong>{_esc(rep_item.get('repeat_count'))}</strong></td>"
            f"<td>{_esc(by_kind.get('media', 0))}</td>"
            f"<td>{_esc(by_kind.get('forward', 0))}</td>"
            f"<td>{_esc(by_kind.get('link', 0))}</td>"
            f"<td>{_esc(by_kind.get('text', 0))}</td>"
            f"<td>{_esc(by_kind.get('semantic', 0))}</td>"
            f"<td>{_esc(rep_item.get('short_phrase_repeats', 0))}</td>"
            "</tr>"
        )
    if not repeater_rows:
        repeater_rows.append('<tr><td colspan="9">No repeated senders recorded.</td></tr>')

    focus_section = ""
    focus = payload.get("member_focus")
    if isinstance(focus, dict) and focus.get("selected_senders"):
        focus_summary = focus.get("summary") if isinstance(focus.get("summary"), dict) else {}
        focus_members = [
            item for item in focus.get("members", ()) if isinstance(item, dict)
        ]
        focus_member_rows = []
        for item in focus_members:
            kinds = item.get("by_kind") if isinstance(item.get("by_kind"), dict) else {}
            kind_text = ", ".join(f"{key}={value}" for key, value in kinds.items() if value)
            focus_member_rows.append(
                "<tr>"
                f"<td><code>{_esc(item.get('sender_pseudonym'))}</code></td>"
                f"<td>{_esc(item.get('total_messages'))}</td>"
                f"<td>{_esc(item.get('analyzed_messages'))}</td>"
                f"<td><strong>{_esc(item.get('group_repeat_count'))}</strong></td>"
                f"<td>{_esc(_pct(item.get('group_duplicate_rate')))}</td>"
                f"<td>{_esc(item.get('self_repeat_count'))}</td>"
                f"<td>{_esc(item.get('with_selected_repeat_count'))}</td>"
                f"<td>{_esc(item.get('against_others_repeat_count'))}</td>"
                f"<td>{_esc(kind_text)}</td>"
                "</tr>"
            )
        if not focus_member_rows:
            focus_member_rows.append('<tr><td colspan="9">No focused members recorded.</td></tr>')

        focus_pair_rows = []
        for pair in focus.get("pairwise_overlap", ())[:30]:
            if not isinstance(pair, dict):
                continue
            kinds = pair.get("by_kind") if isinstance(pair.get("by_kind"), dict) else {}
            kind_text = ", ".join(f"{key}={value}" for key, value in kinds.items() if value)
            focus_pair_rows.append(
                "<tr>"
                f"<td><code>{_esc(pair.get('left_sender'))}</code></td>"
                f"<td><code>{_esc(pair.get('right_sender'))}</code></td>"
                f"<td>{_esc(pair.get('shared_clusters'))}</td>"
                f"<td>{_esc(pair.get('shared_occurrences'))}</td>"
                f"<td>{_esc(kind_text)}</td>"
                "</tr>"
            )

        focus_cluster_rows = []
        for cluster in focus.get("clusters", ())[:20]:
            if not isinstance(cluster, dict):
                continue
            scope_label = "within selected" if cluster.get("scope") == "within_selected" else "repeats group"
            senders = cluster.get("selected_senders")
            sender_text = ", ".join(str(item) for item in senders) if isinstance(senders, list) else ""
            focus_cluster_rows.append(
                "<tr>"
                f"<td>{_esc(cluster.get('kind'))}</td>"
                f"<td>{_esc(scope_label)}</td>"
                f"<td>{_esc(cluster.get('selected_occurrence_count'))} / {_esc(cluster.get('occurrence_count'))}</td>"
                f"<td><code>{_esc(sender_text)}</code></td>"
                f"<td>{_esc(cluster.get('extra_label') or '')}</td>"
                "</tr>"
            )

        pairwise_note = ""
        if focus_summary.get("pairwise_skipped"):
            pairwise_note = (
                "<p>Pairwise overlap is not calculated when more than 10 members "
                "are selected.</p>"
            )
        elif focus_summary.get("pairwise_truncated"):
            pairwise_note = "<p>Only the first 30 pairwise overlaps are shown.</p>"
        pairwise_html = ""
        if focus_pair_rows or pairwise_note:
            pairwise_table = ""
            if focus_pair_rows:
                pairwise_table = (
                    "<table><thead><tr><th>Member A</th><th>Member B</th><th>Shared Clusters</th>"
                    "<th>Shared Occurrences</th><th>Kinds</th></tr></thead>"
                    f"<tbody>{''.join(focus_pair_rows)}</tbody></table>"
                )
            pairwise_html = (
                "<h3>Pairwise Overlap</h3>"
                f"{pairwise_note}{pairwise_table}"
            )
        clusters_note = ""
        if focus_summary.get("clusters_truncated"):
            clusters_note = (
                "<p>Only the first 20 related duplicate clusters are shown.</p>"
            )
        clusters_html = ""
        if focus_cluster_rows or clusters_note:
            clusters_table = ""
            if focus_cluster_rows:
                clusters_table = (
                    "<table><thead><tr><th>Kind</th><th>Scope</th><th>Selected / Total</th>"
                    "<th>Selected Senders</th><th>Label</th></tr></thead>"
                    f"<tbody>{''.join(focus_cluster_rows)}</tbody></table>"
                )
            clusters_html = (
                "<h3>Related Duplicate Clusters</h3>"
                f"{clusters_note}{clusters_table}"
            )
        focus_section = (
            '<section class="card">'
            "<h2>Member Focus (Group Context)</h2>"
            f"<p>Selected members: <strong>{_esc(focus_summary.get('selected_member_count'))}</strong> | "
            f"Analyzed messages: <strong>{_esc(focus_summary.get('selected_analyzed_messages'))}</strong> | "
            f"Group duplicate rate: <strong>{_esc(_pct(focus_summary.get('group_duplicate_rate')))}</strong> | "
            f"Repeats of others: <strong>{_esc(focus_summary.get('repeated_others_messages'))}</strong> | "
            f"Repeats within selection: <strong>{_esc(focus_summary.get('repeated_within_selected_messages'))}</strong> | "
            f"Internal duplicate rate: <strong>{_esc(_pct(focus_summary.get('internal_duplicate_rate')))}</strong></p>"
            "<table><thead><tr><th>Member</th><th>Total</th><th>Analyzed</th><th>Group Repeats</th>"
            "<th>Repeat Rate</th><th>Self</th><th>With Selected</th><th>Others</th><th>Kinds</th></tr></thead>"
            f"<tbody>{''.join(focus_member_rows)}</tbody></table>"
            f"{pairwise_html}"
            f"{clusters_html}"
            "</section>"
        )

    update_rows = []
    for edge in payload.get("semantic_updates", ())[:30]:
        update_rows.append(
            "<tr>"
            f"<td><code>{_esc(edge.get('left_evidence_id'))}</code></td>"
            f"<td><code>{_esc(edge.get('right_evidence_id'))}</code></td>"
            f"<td>{_esc(edge.get('relation'))}</td>"
            f"<td>{_esc(edge.get('reason') or '')}</td>"
            f"<td>{_esc(edge.get('similarity'))}</td>"
            "</tr>"
        )
    for edge in payload.get("semantic_conflicts", ())[:30]:
        update_rows.append(
            "<tr>"
            f"<td><code>{_esc(edge.get('left_evidence_id'))}</code></td>"
            f"<td><code>{_esc(edge.get('right_evidence_id'))}</code></td>"
            f"<td>{_esc(edge.get('relation'))}</td>"
            f"<td>{_esc(edge.get('reason') or '')}</td>"
            f"<td>{_esc(edge.get('similarity'))}</td>"
            "</tr>"
        )
    if not update_rows:
        update_rows.append('<tr><td colspan="5">No same-event updates or conflicts recorded.</td></tr>')

    activity_html = "<p>Activity statistics unavailable.</p>"
    if payload.get("activity"):
        act = payload["activity"].get("activity", {})
        hours = act.get("hour_distribution", [])
        peak_hour = max(hours) if hours else 0
        bars = []
        for hour, count in enumerate(hours):
            width = int(round(100 * count / peak_hour)) if peak_hour else 0
            bars.append(
                '<div class="bar-row">'
                f'<span class="bar-label">{hour:02d}:00</span>'
                f'<div class="bar-track"><div class="bar-fill" style="width:{width}%"></div></div>'
                f'<span class="bar-val">{_esc(count)}</span>'
                "</div>"
            )
        sender_items = "".join(
            f"<li><code>{_esc(item.get('sender'))}</code>: {_esc(item.get('count'))}</li>"
            for item in act.get("top_senders", ())[:15]
        )
        activity_html = (
            f"<p>Analyzed: <strong>{_esc(act.get('messages_analyzed'))}</strong> | "
            f"Unique senders: <strong>{_esc(act.get('unique_senders'))}</strong> | "
            f"Active days: <strong>{_esc(act.get('active_days'))}</strong> | "
            f"Timezone source: <code>{_esc(act.get('timezone_source'))}</code></p>"
            f'<div class="bars">{"".join(bars)}</div>'
            f"<h3>Top Senders</h3><ul>{sender_items or '<li>None</li>'}</ul>"
        )

    topics_html = f"<p>Topics status: <strong>{_esc(sections['topics']['status'])}</strong></p>"
    if payload.get("topics") and payload["topics"].get("topics"):
        topic_items = "".join(
            f"<li><strong>{_esc(item.get('label'))}</strong> "
            f"(count={_esc(item.get('count'))}, evidence={_esc(len(item.get('evidence_ids', ())))})</li>"
            for item in payload["topics"]["topics"]
        )
        topics_html = f"<ul>{topic_items}</ul>"

    narrative_html = f"<p>Narrative status: <strong>{_esc(sections['objective_roast']['status'])}</strong></p>"
    if payload.get("narrative"):
        nar = payload["narrative"]
        claims_html = "".join(
            f"<li>{_esc(item.get('text'))} "
            f"<span class='muted'>(facts: {_esc(', '.join(item.get('fact_ids', ())))}; "
            f"evidence: {_esc(', '.join(item.get('evidence_ids', ())))})</span></li>"
            for item in nar.get("claims", ())
        )
        quotes_html = "".join(
            f"<blockquote><p>{_esc(item.get('text'))}</p>"
            f"<footer>{_esc(item.get('sent_at'))}"
            f"{' (redacted)' if item.get('text_redacted') else ''}</footer></blockquote>"
            for item in nar.get("quotes", ())
        )
        narrative_html = (
            f"<h3>Objective Summary</h3><p>{_esc(nar.get('objective'))}</p>"
            f"<h3>Roast Summary</h3><p>{_esc(nar.get('roast') or 'Style summary omitted.')}</p>"
            f"<h3>Grounded Claims</h3><ul>{claims_html or '<li>None</li>'}</ul>"
            f"<h3>Source Quotes</h3>{quotes_html or '<p>No quotes selected.</p>'}"
        )

    banter_data = payload.get("banter") or {}
    banter_entries = banter_data.get("entries") or {}
    active_banter_key = banter_data.get("active_key")
    active_banter = banter_entries.get(active_banter_key) if isinstance(active_banter_key, str) else None
    if isinstance(active_banter, dict) and active_banter.get("text"):
        target_label = (
            str(active_banter.get("target_sender"))
            if active_banter.get("target_type") == "member" and active_banter.get("target_sender")
            else "Group"
        )
        narrative_html += (
            f"<h3>Active Banter ({_esc(active_banter.get('style_label') or active_banter.get('style'))}"
            f" · {_esc(target_label)})</h3>"
            f"<p>{_esc(active_banter.get('text'))}</p>"
        )

    selected_quotes = payload.get("selected_quotes") or ()
    if selected_quotes:
        selected_quotes_html = "".join(
            f"<blockquote><p>{_esc(item.get('text'))}</p>"
            f"<footer>{_esc(item.get('sent_at'))}"
            f"{' (redacted)' if item.get('text_redacted') else ''}</footer></blockquote>"
            for item in selected_quotes
            if isinstance(item, dict)
        )
        narrative_html += f"<h3>Selected Source Quotes</h3>{selected_quotes_html}"

    section_rows = "".join(
        "<tr>"
        f"<td><code>{_esc(name)}</code></td>"
        f"<td><span class='badge badge-{_esc(info['status'])}'>{_esc(info['status'])}</span></td>"
        f"<td>{_esc(info.get('reason') or '')}</td>"
        f"<td>{_esc(info.get('error_type') or '')}</td>"
        "</tr>"
        for name, info in sections.items()
    )
    limitation_items = "".join(f"<li>{_esc(item)}</li>" for item in payload.get("limitations", ()))
    warning_items = "".join(f"<li><code>{_esc(item)}</code></li>" for item in export_meta["warnings"])

    return "\n".join([
        "<!doctype html>",
        '<html lang="zh-CN">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src \'none\';">',
        f"<title>{_esc(title)}</title>",
        "<style>",
        "body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:1040px;margin:24px auto;padding:0 16px;color:#1f2328;background:#f8fafc;line-height:1.5;}",
        "h1,h2,h3{color:#0f172a;margin-top:24px;}",
        ".card{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:16px 20px;margin:16px 0;}",
        ".warn{background:#fffbeb;border-color:#f59e0b;}",
        "table{width:100%;border-collapse:collapse;font-size:14px;margin-top:8px;}",
        "th,td{border-bottom:1px solid #e2e8f0;padding:8px 10px;text-align:left;vertical-align:top;}",
        "th{background:#f1f5f9;font-weight:600;}",
        "code{background:#f1f5f9;padding:1px 5px;border-radius:4px;font-size:12px;}",
        ".muted{color:#64748b;font-size:13px;}",
        ".badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:600;background:#e2e8f0;}",
        ".badge-available{background:#dcfce7;color:#166534;}",
        ".badge-partial{background:#fef3c7;color:#92400e;}",
        ".badge-disabled,.badge-unavailable{background:#e2e8f0;color:#475569;}",
        ".badge-failed{background:#fee2e2;color:#991b1b;}",
        ".bars{display:grid;gap:4px;margin:12px 0;}",
        ".bar-row{display:grid;grid-template-columns:56px 1fr 48px;gap:8px;align-items:center;font-size:12px;}",
        ".bar-track{background:#e2e8f0;height:10px;border-radius:4px;overflow:hidden;}",
        ".bar-fill{background:#2563eb;height:100%;}",
        ".bar-val{text-align:right;font-variant-numeric:tabular-nums;}",
        "</style>",
        "</head>",
        "<body>",
        f"<h1>{_esc(title)}</h1>",
        f"<p class='muted'>Run <code>{_esc(payload['run_id'])}</code> | Snapshot <code>{_esc(payload['snapshot_id'])}</code> | Status <strong>{_esc(payload['run_status'])}</strong> | Timezone <code>{_esc(payload['timezone'])}</code> | Generated <code>{_esc(payload['generated_at'])}</code></p>",
        '<section class="card warn">',
        "<h2>Privacy &amp; Redaction Notice</h2>",
        f"<p>Redacted: <strong>{_esc(export_meta['redacted'])}</strong> | Excluded: <code>{_esc(', '.join(export_meta['excluded_data']))}</code></p>",
        f"<ul>{warning_items}</ul>",
        "</section>",
        '<section class="card">',
        "<h2>Coverage &amp; Data Quality</h2>",
        f"<p>Status: <strong>{_esc(cov['status'])}</strong> | Top-level messages: <strong>{_esc(cov['total_top_level'])}</strong> | Forward children: <strong>{_esc(cov['forward_child_count'])}</strong> | Media coverage: <strong>{_esc(_pct(cov['media_coverage_ratio']))}</strong></p>",
        f"<p class='muted'>Media totals — eligible: {_esc(cov['media_totals']['eligible'])}, readable: {_esc(cov['media_totals']['readable'])}, missing: {_esc(cov['media_totals']['missing'])}, unsupported: {_esc(cov['media_totals']['unsupported'])}, failed: {_esc(cov['media_totals']['failed'])}, not_requested: {_esc(cov['media_totals']['not_requested'])}</p>",
        "</section>",
        '<section class="card">',
        "<h2>Repetition &amp; Denominators</h2>",
        f"<p>Overall confirmed duplicate rate (top-level union): <strong>{_esc(_pct(overall['duplicate_rate']))}</strong> "
        f"({_esc(overall['confirmed_duplicate_messages'] if overall['confirmed_duplicate_messages'] is not None else 'N/A')} / "
        f"{_esc(overall['analyzed_messages'] if overall['analyzed_messages'] is not None else 'N/A')}; "
        f"coverage {_esc(_pct(overall['coverage_ratio']))})</p>",
        f"<table><thead><tr><th>Type</th><th>Eligible</th><th>Analyzed</th><th>Unresolved</th><th>Coverage</th><th>Confirmed Dupes</th><th>Dupe Rate</th><th>Clusters</th></tr></thead><tbody>{''.join(type_rows)}</tbody></table>",
        f"<p class='muted'>Separate non-duplicate counts — short phrases: {_esc(sep['short_phrase_duplicate_occurrences'])}, meme template clusters: {_esc(sep['meme_template_clusters'])}, near-duplicate media candidates: {_esc(sep['near_duplicate_candidates'])}, same-event updates: {_esc(sep['same_event_update_count'])}, contradictions: {_esc(sep['contradictory_count'])}, uncertain: {_esc(sep['uncertain_count'])}, review-required semantic dupes: {_esc(sep['review_required_duplicate_occurrences'])}</p>",
        "</section>",
        '<section class="card">',
        "<h2>High-Frequency Memes &amp; Media Clusters</h2>",
        f"<table><thead><tr><th>Cluster</th><th>Relation</th><th>Kinds</th><th>Reuse Freq</th><th>Confirmed Dupes</th><th>Senders</th><th>First Seen</th><th>Last Seen</th></tr></thead><tbody>{''.join(meme_rows)}</tbody></table>",
        "</section>",
        '<section class="card">',
        "<h2>Duplicate Links, Merged Forwards &amp; Semantic Updates / Conflicts</h2>",
        f"<table><thead><tr><th>Link Cluster</th><th>Canonical URL</th><th>Occurrences</th><th>Senders</th><th>Title Variants</th></tr></thead><tbody>{''.join(link_rows)}</tbody></table>",
        f"<table><thead><tr><th>Forward Bundle</th><th>Items</th><th>Occurrences</th><th>Senders</th><th>First Seen</th><th>Last Seen</th></tr></thead><tbody>{''.join(forward_rows)}</tbody></table>",
        f"<table><thead><tr><th>Older Evidence</th><th>Newer Evidence</th><th>Relation</th><th>Reason</th><th>Similarity</th></tr></thead><tbody>{''.join(update_rows)}</tbody></table>",
        "</section>",
        '<section class="card">',
        "<h2>Top Repeaters</h2>",
        f"<table><thead><tr><th>Rank</th><th>Member</th><th>Repeats</th><th>Media</th><th>Forward</th><th>Link</th><th>Text</th><th>Semantic</th><th>Short Phrases</th></tr></thead><tbody>{''.join(repeater_rows)}</tbody></table>",
        "</section>",
        focus_section,
        '<section class="card">',
        "<h2>Activity Distribution</h2>",
        activity_html,
        "</section>",
        '<section class="card">',
        "<h2>Topics</h2>",
        topics_html,
        "</section>",
        '<section class="card">',
        "<h2>Objective &amp; Roast Summary</h2>",
        narrative_html,
        "</section>",
        '<section class="card">',
        "<h2>Stage Status &amp; Limitations</h2>",
        f"<table><thead><tr><th>Section</th><th>Status</th><th>Reason</th><th>Error</th></tr></thead><tbody>{section_rows}</tbody></table>",
        f"<h3>Limitations</h3><ul>{limitation_items}</ul>",
        "</section>",
        "</body>",
        "</html>",
    ])


def _estimate_png_bytes(payload: Mapping[str, Any]) -> int:
    repeaters = payload.get("repeaters")
    repeater_count = len(repeaters) if isinstance(repeaters, Sequence) else 0
    memes = payload.get("memes")
    meme_count = len(memes) if isinstance(memes, Sequence) else 0

    narrative = payload.get("narrative")
    summary_chars = 0
    quote_count = 0
    if isinstance(narrative, Mapping):
        for key in ("objective", "roast"):
            val = narrative.get(key)
            if isinstance(val, str):
                summary_chars += len(val)
        quotes = narrative.get("quotes")
        if isinstance(quotes, Sequence):
            quote_count += len(quotes)

    selected_quotes = payload.get("selected_quotes")
    if isinstance(selected_quotes, Sequence) and selected_quotes:
        quote_count = len(selected_quotes)

    banter = payload.get("banter")
    banter_chars = 0
    if isinstance(banter, Mapping):
        entries = banter.get("entries")
        active_key = banter.get("active_key")
        if isinstance(entries, Mapping) and isinstance(active_key, str):
            entry = entries.get(active_key)
            if isinstance(entry, Mapping) and isinstance(entry.get("text"), str):
                banter_chars = len(entry["text"])

    estimated = (
        120_000
        + min(repeater_count, 20) * 6_500
        + min(meme_count, 20) * 4_500
        + min(quote_count, 12) * 5_500
        + min(banter_chars, 2_000) * 35
        + min(summary_chars, 4_000) * 25
    )
    return max(32_000, estimated)


def _encode_png_preview_data_url(png_bytes: bytes, *, max_width: int = 540) -> str:
    with Image.open(io.BytesIO(png_bytes)) as img:
        width, height = img.size
        if width > max_width and width > 0 and height > 0:
            scaled_height = max(1, round(height * (max_width / width)))
            with img.resize((max_width, scaled_height), Image.Resampling.LANCZOS) as resized:
                buf = io.BytesIO()
                resized.save(buf, format="PNG", optimize=True)
                encoded = base64.b64encode(buf.getvalue()).decode("ascii")
        else:
            encoded = base64.b64encode(png_bytes).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def preview_export(
    report: AnalysisReport,
    *,
    format: str = "html",
    options: ExportOptions | None = None,
    destination: str = "local_file",
    precomputed_bytes: int | None = None,
    include_png_preview: bool = False,
) -> RedactionPreview:
    """Build a redaction preview and byte-size estimate prior to saving/sharing."""
    if format not in ("html", "json", "png"):
        raise ValueError("export format must be 'html', 'json' or 'png'")
    if not isinstance(destination, str) or not destination.strip():
        raise ValueError("destination must be a non-empty string")
    if precomputed_bytes is not None and (
        isinstance(precomputed_bytes, bool)
        or not isinstance(precomputed_bytes, int)
        or precomputed_bytes < 0
    ):
        raise ValueError("precomputed_bytes must be a non-negative integer or None")
    if not isinstance(include_png_preview, bool):
        raise ValueError("include_png_preview must be a boolean")
    selected = options or ExportOptions()
    preview_data_url: str | None = None
    if precomputed_bytes is not None:
        estimated_bytes = precomputed_bytes
    elif format == "png":
        if include_png_preview:
            png_bytes = export_report_png(report, selected)
            estimated_bytes = len(png_bytes)
            preview_data_url = _encode_png_preview_data_url(png_bytes)
        else:
            sanitized = sanitize_report_for_export(report, selected)
            estimated_bytes = _estimate_png_bytes(sanitized)
    elif format == "html":
        estimated_bytes = len(export_report_html(report, selected).encode("utf-8"))
    else:
        estimated_bytes = len(export_report_json(report, selected).encode("utf-8"))
    excluded, warnings = _export_policy(report, selected)
    included = tuple(
        name
        for name, status in report.sections.items()
        if status.status in ("available", "partial")
    )
    return RedactionPreview(
        format=format,
        destination=destination.strip(),
        redact=selected.redact,
        included_sections=included,
        excluded_data=excluded,
        warnings=warnings,
        estimated_bytes=estimated_bytes,
        preview_data_url=preview_data_url,
    )


def write_report_export(
    report: AnalysisReport,
    target_dir: Path | str,
    filename: str,
    *,
    format: str = "html",
    options: ExportOptions | None = None,
) -> tuple[Path, RedactionPreview]:
    """Write a sanitized report inside ``target_dir`` without allowing path traversal."""
    if format not in ("html", "json", "png"):
        raise ValueError("export format must be 'html', 'json' or 'png'")
    root = Path(target_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    target = resolve_safe_path(root, filename)
    if target is None:
        raise ValueError("export filename escapes target directory")
    selected = options or ExportOptions()
    if format == "png":
        raw_bytes = export_report_png(report, selected)
    else:
        content = (
            export_report_html(report, selected)
            if format == "html"
            else export_report_json(report, selected)
        )
        raw_bytes = content.encode("utf-8")
    preview = preview_export(
        report,
        format=format,
        options=selected,
        destination="local_file",
        precomputed_bytes=len(raw_bytes),
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_bytes(raw_bytes)
    ensure_private_file(temporary)
    os.replace(temporary, target)
    ensure_private_file(target)
    return target, preview
