"""Local Pillow PNG summary poster renderer for ChatLens reports.

Renders sanitized, already-verified metrics, objective summaries, topics,
grounded banter and repeater rankings using the Moect theme palette and
bundled HarmonyOS Sans SC fonts without calling external services.
"""
from __future__ import annotations

import io
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from core.themes import ACCENT_IDS, palette

_CANVAS_WIDTH = 1080
_MAX_CANVAS_HEIGHT = 4800
_MARGIN = 48
_CARD_WIDTH = _CANVAS_WIDTH - _MARGIN * 2
_CARD_PAD = 32
_CARD_TEXT_WIDTH = _CARD_WIDTH - _CARD_PAD * 2
_CARD_GAP = 22
_RADIUS = 26


def _hex_rgb(color: str) -> tuple[int, int, int]:
    value = str(color or "#000000").lstrip("#")
    if len(value) != 6:
        return (0, 0, 0)
    return tuple(int(value[index:index + 2], 16) for index in (0, 2, 4))  # type: ignore[return-value]


def _mix_rgb(left: tuple[int, int, int], right: tuple[int, int, int], weight: float) -> tuple[int, int, int]:
    w = max(0.0, min(1.0, float(weight)))
    return tuple(round(a * (1.0 - w) + b * w) for a, b in zip(left, right))  # type: ignore[return-value]


def _find_font_path(weight: str) -> Path | None:
    stem = "HarmonyOS_Sans_SC_Medium" if weight == "medium" else "HarmonyOS_Sans_SC_Regular"
    roots: list[Path] = [Path(__file__).resolve().parents[2]]
    meipass = getattr(sys, "_MEIPASS", None)
    if isinstance(meipass, str) and meipass:
        roots.insert(0, Path(meipass))
    for root in roots:
        direct = root / "frontend" / "fonts" / f"{stem}.ttf"
        if direct.is_file():
            return direct
        assets = root / "ui-qce" / "assets"
        if assets.is_dir():
            for candidate in sorted(assets.glob(f"{stem}*.ttf")):
                if candidate.is_file():
                    return candidate
    if os.name == "nt":
        win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        for name in ("msyh.ttc", "msyhbd.ttc", "simhei.ttf"):
            candidate = win_fonts / name
            if candidate.is_file():
                return candidate
    else:
        for candidate in (
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
            Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc"),
            Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        ):
            if candidate.is_file():
                return candidate
    return None


def _load_font(size: int, weight: str = "regular") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = _find_font_path(weight)
    if path is None and weight == "medium":
        path = _find_font_path("regular")
    if path is not None:
        try:
            return ImageFont.truetype(str(path), size=size)
        except OSError:
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: Any) -> float:
    if not text:
        return 0.0
    try:
        return float(draw.textlength(text, font=font))
    except Exception:
        bbox = draw.textbbox((0, 0), text, font=font)
        return float(bbox[2] - bbox[0])


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: Any,
    max_width: float,
    *,
    max_lines: int = 12,
) -> list[str]:
    cleaned = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not cleaned:
        return []
    lines: list[str] = []
    paragraphs = cleaned.split("\n")
    truncated = False
    for paragraph in paragraphs:
        if not paragraph:
            if lines and len(lines) < max_lines:
                lines.append("")
            continue
        current = ""
        for ch in paragraph:
            candidate = current + ch
            if _text_width(draw, candidate, font) <= max_width or not current:
                current = candidate
            else:
                lines.append(current)
                current = ch
                if len(lines) >= max_lines:
                    truncated = True
                    break
        if truncated:
            break
        if current:
            lines.append(current)
            if len(lines) >= max_lines:
                truncated = True
                break
    if truncated and len(lines) >= max_lines:
        last = lines[max_lines - 1].rstrip()
        while last and _text_width(draw, last + "…", font) > max_width:
            last = last[:-1]
        lines = lines[: max_lines - 1] + [f"{last}…"]
    return lines


def _pct_text(value: Any) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "—"
    return f"{value * 100:.1f}%"


def _date_label(value: Any) -> str:
    if not isinstance(value, str) or not value:
        return ""
    return value[:10]


def _display_sender(value: Any) -> str:
    if not isinstance(value, str) or not value:
        return "群成员"
    if value.startswith("member_#"):
        return f"群友 #{value[len('member_#'):]}"
    return value


def _active_banter(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    banter = payload.get("banter")
    if isinstance(banter, Mapping):
        entries = banter.get("entries")
        active_key = banter.get("active_key")
        if isinstance(entries, Mapping):
            if isinstance(active_key, str) and isinstance(entries.get(active_key), Mapping):
                return dict(entries[active_key])
            for entry in entries.values():
                if isinstance(entry, Mapping) and str(entry.get("text") or "").strip():
                    return dict(entry)
    narrative = payload.get("narrative")
    if isinstance(narrative, Mapping):
        roast = str(narrative.get("roast") or "").strip()
        if roast:
            return {
                "style_label": "温和调侃",
                "target_type": "group",
                "target_sender": None,
                "text": roast,
            }
    return None


def render_report_poster_png(
    payload: Mapping[str, Any],
    *,
    title: str | None = None,
    theme_mode: str = "light",
    accent: str = "violet",
) -> bytes:
    """Render a sanitized report dictionary into an HD PNG summary poster."""
    mode = "dark" if theme_mode == "dark" else "light"
    chosen_accent = accent if accent in ACCENT_IDS else "violet"
    colors = palette(mode, chosen_accent)

    bg_rgb = _hex_rgb(colors["background"])
    card_rgb = _hex_rgb(colors["card"])
    fg_rgb = _hex_rgb(colors["foreground"])
    muted_rgb = _hex_rgb(colors["muted"])
    muted_fg_rgb = _hex_rgb(colors["muted-foreground"])
    primary_rgb = _hex_rgb(colors["primary"])
    primary_fg_rgb = _hex_rgb(colors["primary-foreground"])
    secondary_rgb = _hex_rgb(colors["secondary"])
    secondary_fg_rgb = _hex_rgb(colors["secondary-foreground"])
    accent_rgb = _hex_rgb(colors["accent"])
    accent_fg_rgb = _hex_rgb(colors["accent-foreground"])
    border_rgb = _hex_rgb(colors["border"])

    banter_bg_rgb = _mix_rgb(card_rgb, primary_rgb, 0.10 if mode == "dark" else 0.06)
    quote_bg_rgb = _mix_rgb(card_rgb, muted_rgb, 0.55)

    fonts = {
        "eyebrow": _load_font(20, "medium"),
        "title": _load_font(38, "medium"),
        "section": _load_font(26, "medium"),
        "metric": _load_font(40, "medium"),
        "body": _load_font(23, "regular"),
        "body_med": _load_font(23, "medium"),
        "sub": _load_font(19, "regular"),
        "pill": _load_font(18, "medium"),
        "footer": _load_font(18, "regular"),
    }

    cov = payload.get("coverage") if isinstance(payload.get("coverage"), Mapping) else {}
    rep = payload.get("repetition") if isinstance(payload.get("repetition"), Mapping) else {}
    overall = rep.get("overall") if isinstance(rep.get("overall"), Mapping) else {}
    sep = rep.get("separate_counts") if isinstance(rep.get("separate_counts"), Mapping) else {}
    activity_outer = payload.get("activity") if isinstance(payload.get("activity"), Mapping) else {}
    activity = activity_outer.get("activity") if isinstance(activity_outer.get("activity"), Mapping) else {}
    narrative = payload.get("narrative") if isinstance(payload.get("narrative"), Mapping) else {}
    topics_outer = payload.get("topics") if isinstance(payload.get("topics"), Mapping) else {}
    dup_clusters = payload.get("duplicate_clusters") if isinstance(payload.get("duplicate_clusters"), Mapping) else {}
    memes = payload.get("memes") if isinstance(payload.get("memes"), Sequence) else ()
    forwards = dup_clusters.get("forwards") if isinstance(dup_clusters.get("forwards"), Sequence) else ()
    repeaters = payload.get("repeaters") if isinstance(payload.get("repeaters"), Sequence) else ()
    export_meta = payload.get("export_metadata") if isinstance(payload.get("export_metadata"), Mapping) else {}

    scratch = ImageDraw.Draw(Image.new("RGB", (1, 1)))

    # Prepare text & layout blocks
    group_title = str(
        title
        or payload.get("group_name")
        or payload.get("group_id")
        or "群聊分析海报"
    ).strip()
    title_lines = _wrap_text(scratch, group_title, fonts["title"], _CARD_TEXT_WIDTH, max_lines=2)

    time_range = payload.get("time_range") if isinstance(payload.get("time_range"), Mapping) else {}
    start_lbl = _date_label(time_range.get("start")) or _date_label(cov.get("earliest_at"))
    end_lbl = _date_label(time_range.get("end")) or _date_label(cov.get("latest_at"))
    span_text = f"{start_lbl} 至 {end_lbl}" if (start_lbl or end_lbl) else "全量范围"
    cov_status = str(cov.get("status") or "partial")
    cov_label = {"good": "覆盖良好", "partial": "部分覆盖", "empty": "暂无消息"}.get(cov_status, "部分覆盖")
    redact_label = "默认脱敏" if export_meta.get("redacted", True) else "未脱敏（注意隐私）"

    # Metrics (2x2)
    analyzed_val = overall.get("analyzed_messages")
    if analyzed_val is None:
        analyzed_val = cov.get("total_top_level", 0)
    confirmed_val = overall.get("confirmed_duplicate_messages")
    confirmed_val = 0 if confirmed_val is None else confirmed_val
    busiest_hour = activity.get("busiest_hour") if isinstance(activity.get("busiest_hour"), Mapping) else None
    hour_sub = (
        f"高峰 {busiest_hour.get('hour', 0):02d}:00 · {busiest_hour.get('count', 0)} 条"
        if busiest_hour
        else "暂无时段分布"
    )
    active_days = activity.get("active_days")
    metrics = [
        ("可分析消息", str(analyzed_val), f"覆盖率 {_pct_text(overall.get('coverage_ratio'))}"),
        ("确认重复率", _pct_text(overall.get("duplicate_rate")), f"重复 {confirmed_val} / {analyzed_val}"),
        ("活跃天数", f"{active_days} 天" if active_days is not None else "—", hour_sub),
        ("梗图与合并转发", f"{len(memes)} / {len(forwards)}", f"模板变体 {int(sep.get('meme_template_clusters', 0))} 组"),
    ]

    # Objective summary + topics
    objective_text = str(narrative.get("objective") or "").strip()
    if not objective_text:
        objective_text = (
            f"本次本地只读分析共统计 {int(cov.get('total_top_level', 0))} 条顶层消息"
            f"（含 {int(cov.get('forward_child_count', 0))} 条转发子消息），"
            f"识别出 {len(memes)} 组高频梗图与 {len(forwards)} 组重复合并转发聊天记录。"
        )
    objective_lines = _wrap_text(scratch, objective_text, fonts["body"], _CARD_TEXT_WIDTH, max_lines=10)
    topic_items: list[str] = []
    raw_topics = topics_outer.get("topics") or narrative.get("topics") or ()
    if isinstance(raw_topics, Sequence):
        for item in raw_topics[:6]:
            if isinstance(item, Mapping) and str(item.get("label") or "").strip():
                lbl = str(item["label"]).strip()
                cnt = item.get("count")
                topic_items.append(f"{lbl} · {cnt}" if isinstance(cnt, int) else lbl)

    # Banter
    active_banter = _active_banter(payload)
    if active_banter is not None:
        banter_style = str(active_banter.get("style_label") or "温和调侃")
        banter_target = (
            f"点名 {_display_sender(active_banter.get('target_sender'))}"
            if active_banter.get("target_type") == "member"
            else "群整体氛围"
        )
        banter_lines = _wrap_text(scratch, str(active_banter.get("text") or ""), fonts["body"], _CARD_TEXT_WIDTH - 18, max_lines=12)
    else:
        banter_style = "趣味打趣"
        banter_target = "未生成"
        banter_lines = _wrap_text(
            scratch,
            "本次未启用 LLM 打趣，海报仅呈现已核验的本地统计与复读榜数据。",
            fonts["body"],
            _CARD_TEXT_WIDTH - 18,
            max_lines=4,
        )

    # Top repeaters (up to 5)
    top_repeaters = [
        dict(item)
        for item in repeaters[:5]
        if isinstance(item, Mapping) and int(item.get("repeat_count", 0)) > 0
    ]
    max_repeat = max((int(item["repeat_count"]) for item in top_repeaters), default=1)

    # Quotes (up to 3)
    raw_quotes = payload.get("selected_quotes") or narrative.get("quotes") or ()
    quotes = [
        dict(item)
        for item in (raw_quotes[:3] if isinstance(raw_quotes, Sequence) else ())
        if isinstance(item, Mapping) and str(item.get("text") or "").strip()
    ]

    # Pre-measure layout heights
    header_h = 34 + 34 + len(title_lines) * 48 + 14 + 34 + 28
    bento_row_h = 148
    bento_h = bento_row_h * 2 + 20

    topics_rows = 1 if topic_items else 0
    if topic_items:
        x_cursor = 0.0
        for tag in topic_items:
            tw = _text_width(scratch, tag, fonts["pill"]) + 28
            if x_cursor + tw > _CARD_TEXT_WIDTH and x_cursor > 0:
                topics_rows += 1
                x_cursor = tw + 10
            else:
                x_cursor += tw + 10
    summary_h = 28 + 38 + len(objective_lines) * 34 + (20 + topics_rows * 40 if topic_items else 0) + 28
    banter_h = 28 + 42 + 12 + len(banter_lines) * 34 + 28

    repeaters_h = 0
    if top_repeaters:
        repeaters_h = 28 + 42 + len(top_repeaters) * 92 + 20

    quotes_wrapped: list[tuple[list[str], str]] = []
    quotes_h = 0
    if quotes:
        quotes_h = 28 + 42
        for quote in quotes:
            qlines = _wrap_text(scratch, str(quote.get("text") or ""), fonts["body"], _CARD_TEXT_WIDTH - 24, max_lines=3)
            qfoot = _date_label(quote.get("sent_at"))
            if quote.get("sender_pseudonym"):
                qfoot = f"{_display_sender(quote['sender_pseudonym'])} · {qfoot}" if qfoot else _display_sender(quote["sender_pseudonym"])
            quotes_wrapped.append((qlines, qfoot))
            quotes_h += len(qlines) * 32 + 34 + 14
        quotes_h += 14

    footer_h = 64
    total_height = _MARGIN + header_h + _CARD_GAP + bento_h + _CARD_GAP + summary_h + _CARD_GAP + banter_h
    if repeaters_h:
        total_height += _CARD_GAP + repeaters_h
    if quotes_h:
        total_height += _CARD_GAP + quotes_h
    total_height += _CARD_GAP + footer_h + _MARGIN
    canvas_height = min(_MAX_CANVAS_HEIGHT, max(900, total_height))

    canvas = Image.new("RGB", (_CANVAS_WIDTH, canvas_height), bg_rgb)
    draw = ImageDraw.Draw(canvas)

    def draw_pill(x: int, y: int, label: str, fill: tuple[int, int, int], text_color: tuple[int, int, int], font: Any) -> int:
        tw = int(_text_width(draw, label, font))
        pw = tw + 26
        ph = 32
        draw.rounded_rectangle((x, y, x + pw, y + ph), radius=16, fill=fill)
        draw.text((x + 13, y + 6), label, font=font, fill=text_color)
        return pw

    y = _MARGIN

    # 1. Header Card
    draw.rounded_rectangle(
        (_MARGIN, y, _MARGIN + _CARD_WIDTH, y + header_h),
        radius=_RADIUS,
        fill=card_rgb,
        outline=border_rgb,
        width=2,
    )
    draw.rounded_rectangle((_MARGIN, y, _MARGIN + _CARD_WIDTH, y + 10), radius=6, fill=primary_rgb)
    cy = y + 30
    pw = draw_pill(_MARGIN + _CARD_PAD, cy, "ChatLens 群聊洞察海报", secondary_rgb, secondary_fg_rgb, fonts["pill"])
    pw2 = draw_pill(_MARGIN + _CARD_PAD + pw + 10, cy, cov_label, accent_rgb, accent_fg_rgb, fonts["pill"])
    draw_pill(_MARGIN + _CARD_PAD + pw + pw2 + 20, cy, redact_label, muted_rgb, muted_fg_rgb, fonts["pill"])
    cy += 44
    for line in title_lines:
        draw.text((_MARGIN + _CARD_PAD, cy), line, font=fonts["title"], fill=fg_rgb)
        cy += 48
    cy += 8
    draw.text((_MARGIN + _CARD_PAD, cy), f"统计范围：{span_text}", font=fonts["sub"], fill=muted_fg_rgb)
    y += header_h + _CARD_GAP

    # 2. Bento 2x2 Metrics
    cell_w = (_CARD_WIDTH - 20) // 2
    for idx, (label, val, sub) in enumerate(metrics):
        col = idx % 2
        row = idx // 2
        cx = _MARGIN + col * (cell_w + 20)
        cy_cell = y + row * (bento_row_h + 20)
        draw.rounded_rectangle(
            (cx, cy_cell, cx + cell_w, cy_cell + bento_row_h),
            radius=_RADIUS,
            fill=card_rgb,
            outline=border_rgb,
            width=2,
        )
        draw.text((cx + 28, cy_cell + 22), label, font=fonts["sub"], fill=muted_fg_rgb)
        draw.text((cx + 28, cy_cell + 54), val, font=fonts["metric"], fill=primary_rgb if idx == 1 else fg_rgb)
        draw.text((cx + 28, cy_cell + 106), sub, font=fonts["sub"], fill=muted_fg_rgb)
    y += bento_h + _CARD_GAP

    # 3. Objective Summary & Topics
    draw.rounded_rectangle(
        (_MARGIN, y, _MARGIN + _CARD_WIDTH, y + summary_h),
        radius=_RADIUS,
        fill=card_rgb,
        outline=border_rgb,
        width=2,
    )
    cy = y + 28
    draw.text((_MARGIN + _CARD_PAD, cy), "群聊客观总结", font=fonts["section"], fill=fg_rgb)
    cy += 38
    for line in objective_lines:
        draw.text((_MARGIN + _CARD_PAD, cy), line, font=fonts["body"], fill=fg_rgb)
        cy += 34
    if topic_items:
        cy += 14
        tx = _MARGIN + _CARD_PAD
        for tag in topic_items:
            tag_w = int(_text_width(draw, tag, fonts["pill"])) + 28
            if tx + tag_w > _MARGIN + _CARD_WIDTH - _CARD_PAD and tx > _MARGIN + _CARD_PAD:
                tx = _MARGIN + _CARD_PAD
                cy += 40
            draw_pill(tx, cy, tag, secondary_rgb, secondary_fg_rgb, fonts["pill"])
            tx += tag_w + 10
    y += summary_h + _CARD_GAP

    # 4. Banter Spotlight Card
    draw.rounded_rectangle(
        (_MARGIN, y, _MARGIN + _CARD_WIDTH, y + banter_h),
        radius=_RADIUS,
        fill=banter_bg_rgb,
        outline=primary_rgb,
        width=2,
    )
    draw.rounded_rectangle((_MARGIN + 22, y + 28, _MARGIN + 28, y + banter_h - 28), radius=3, fill=primary_rgb)
    cy = y + 28
    pw_b = draw_pill(_MARGIN + _CARD_PAD + 10, cy, banter_style, primary_rgb, primary_fg_rgb, fonts["pill"])
    draw_pill(_MARGIN + _CARD_PAD + 20 + pw_b, cy, banter_target, card_rgb, fg_rgb, fonts["pill"])
    cy += 48
    for line in banter_lines:
        draw.text((_MARGIN + _CARD_PAD + 10, cy), line, font=fonts["body_med"], fill=fg_rgb)
        cy += 34
    y += banter_h + _CARD_GAP

    # 5. Top Repeaters Leaderboard
    if repeaters_h and y + repeaters_h + _CARD_GAP + footer_h + _MARGIN <= canvas_height:
        draw.rounded_rectangle(
            (_MARGIN, y, _MARGIN + _CARD_WIDTH, y + repeaters_h),
            radius=_RADIUS,
            fill=card_rgb,
            outline=border_rgb,
            width=2,
        )
        cy = y + 28
        draw.text((_MARGIN + _CARD_PAD, cy), "高频复读 / 火星群友榜", font=fonts["section"], fill=fg_rgb)
        cy += 44
        kind_names = (("media", "梗图"), ("forward", "转发"), ("link", "链接"), ("text", "文本"), ("semantic", "语义"))
        for item in top_repeaters:
            rank = int(item.get("rank", 1))
            sender_lbl = _display_sender(item.get("sender_pseudonym"))
            rep_count = int(item.get("repeat_count", 0))
            by_kind = item.get("by_kind") if isinstance(item.get("by_kind"), Mapping) else {}
            parts = [f"{label} {int(by_kind[k])}" for k, label in kind_names if int(by_kind.get(k, 0)) > 0]
            short_n = int(item.get("short_phrase_repeats", 0) or 0)
            if short_n > 0:
                parts.append(f"队形 {short_n}")
            breakdown = " · ".join(parts) or "重复发送"

            draw.text((_MARGIN + _CARD_PAD, cy), f"#{rank}  {sender_lbl}", font=fonts["body_med"], fill=fg_rgb)
            count_text = f"重复 {rep_count} 次"
            cw_text = _text_width(draw, count_text, fonts["body_med"])
            draw.text((_MARGIN + _CARD_WIDTH - _CARD_PAD - cw_text, cy), count_text, font=fonts["body_med"], fill=primary_rgb)

            bar_y = cy + 34
            bar_w = _CARD_TEXT_WIDTH
            draw.rounded_rectangle((_MARGIN + _CARD_PAD, bar_y, _MARGIN + _CARD_PAD + bar_w, bar_y + 12), radius=6, fill=muted_rgb)
            fill_w = max(18, int(bar_w * (rep_count / max(1, max_repeat))))
            draw.rounded_rectangle((_MARGIN + _CARD_PAD, bar_y, _MARGIN + _CARD_PAD + fill_w, bar_y + 12), radius=6, fill=primary_rgb)

            draw.text((_MARGIN + _CARD_PAD, bar_y + 18), breakdown, font=fonts["sub"], fill=muted_fg_rgb)
            cy += 92
        y += repeaters_h + _CARD_GAP

    # 6. Quotes
    if quotes_h and y + quotes_h + _CARD_GAP + footer_h + _MARGIN <= canvas_height:
        draw.rounded_rectangle(
            (_MARGIN, y, _MARGIN + _CARD_WIDTH, y + quotes_h),
            radius=_RADIUS,
            fill=card_rgb,
            outline=border_rgb,
            width=2,
        )
        cy = y + 28
        draw.text((_MARGIN + _CARD_PAD, cy), "精选原文摘录", font=fonts["section"], fill=fg_rgb)
        cy += 42
        for qlines, qfoot in quotes_wrapped:
            block_h = len(qlines) * 32 + 34
            draw.rounded_rectangle(
                (_MARGIN + _CARD_PAD, cy, _MARGIN + _CARD_WIDTH - _CARD_PAD, cy + block_h),
                radius=14,
                fill=quote_bg_rgb,
            )
            draw.rounded_rectangle((_MARGIN + _CARD_PAD + 10, cy + 10, _MARGIN + _CARD_PAD + 14, cy + block_h - 10), radius=2, fill=primary_rgb)
            qy = cy + 10
            for line in qlines:
                draw.text((_MARGIN + _CARD_PAD + 24, qy), line, font=fonts["body"], fill=fg_rgb)
                qy += 32
            draw.text((_MARGIN + _CARD_PAD + 24, qy), qfoot, font=fonts["sub"], fill=muted_fg_rgb)
            cy += block_h + 14
        y += quotes_h + _CARD_GAP

    # 7. Footer
    gen_date = _date_label(payload.get("generated_at"))
    footer_text = f"Moect ChatLens 本机只读分析 · {redact_label}" + (f" · {gen_date}" if gen_date else "")
    draw.text((_MARGIN + 8, min(canvas_height - _MARGIN - 24, y + 12)), footer_text, font=fonts["footer"], fill=muted_fg_rgb)

    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()
