"""Deterministic image, GIF and sticker duplicate detection.

The first pass groups readable main media by SHA-256. Perceptual candidates are
kept separate from exact duplicates, and missing/unreadable/thumbnail assets are
never treated as unique or duplicate evidence.

Configuration (``AnalysisContext.config``):
- ``media_root``: optional absolute approved root for near-image reads. When
  supplied, available files are re-hashed for exact grouping; without it valid
  snapshot hashes are used and perceptual candidates are skipped.
- ``phash_threshold``: 0..63 Hamming threshold, default 10.
- ``max_candidate_pairs`` / ``max_rejected_pairs`` / ``max_near_groups``:
  bounded near comparison and rejected-edge retention.
- ``max_frames``: sampled GIF/WebP frames, 2..10 (default 5).
- ``max_clusters`` / ``max_member_ids`` / ``max_evidence_ids``: bounded output.

Output keeps ``clusters`` (exact SHA-256 groups with one caption, or
``same_meme_template`` groups with changed captions) separate from ``candidates``
(near, same-template or uncertain pairs) and bounded ``rejected`` edges.
Caption comparison uses normalized message text only and emits a count, not
caption hashes; OCR is intentionally not part of CL-03.
"""
from __future__ import annotations

import hashlib
import math
import struct
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from PIL import Image, ImageChops, UnidentifiedImageError

from analytics.analyzer import (
    AnalysisContext,
    AnalysisResult,
    Analyzer,
    Cancellation,
    ProgressReporter,
)
from analytics.media_limits import (
    MAX_IMAGE_FRAMES,
    MAX_IMAGE_TOTAL_PIXELS,
    MAX_MEDIA_FILE_BYTES,
    SUPPORTED_IMAGE_FORMATS,
)
from analytics.models import (
    ForwardChild,
    MediaQuality,
    MediaRef,
    MediaRole,
    MediaStatus,
    Snapshot,
)
from analytics.privacy import resolve_safe_path

_IMAGE_KINDS = frozenset({"image", "emoji", "sticker"})
_PLACEHOLDER_CAPTIONS = frozenset({
    "[图片]", "[表情]", "[动画表情]", "[GIF]", "[gif]", "[视频]", "[语音]", "[文件]",
})
_MAX_ASPECT_DELTA = 0.25
_UNCERTAIN_ASPECT_DELTA = 0.05
_MAX_DURATION_DELTA = 0.25
_UNCERTAIN_DURATION_DELTA = 0.05
_DCT_SIZE = 32
_HASH_SIZE = 8
# Near-flat thumbnails have little AC energy; check brightness only when
# both frames are near-flat. These are 8-bit normalized luminance values.
_FLAT_LUMA_RANGE = 8
_MAX_FLAT_LUMA_DELTA = 24
_COS_HALF = tuple(
    tuple(math.cos((2 * position + 1) * frequency * math.pi / (2 * _DCT_SIZE)) for position in range(16))
    for frequency in range(_HASH_SIZE)
)
_C1 = _COS_HALF[1]
_C2 = _COS_HALF[2][:8]
_C3 = _COS_HALF[3]
_C4 = _COS_HALF[4][:4]
_C5 = _COS_HALF[5]
_C6 = _COS_HALF[6][:8]
_C7 = _COS_HALF[7]
_SUPPORTED_IMAGE_FORMATS = tuple(sorted(SUPPORTED_IMAGE_FORMATS))
_UNPACK_1024 = struct.Struct("1024B").unpack
_EXIF_ORIENTATION_TAG = 274
_EXIF_FORMATS = frozenset({"JPEG", "WEBP", "PNG"})
_EXIF_SWAP_DIMENSIONS = frozenset({5, 6, 7, 8})
_EXIF_TRANSPOSE_METHODS = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


@dataclass(frozen=True)
class _Config:
    media_root: Path | None = None
    phash_threshold: int = 10
    max_candidate_pairs: int = 1000
    max_rejected_pairs: int = 1000
    max_near_groups: int = 5000
    max_frames: int = 5
    max_clusters: int = 1000
    max_member_ids: int = 1000
    max_evidence_ids: int = 5000

    @classmethod
    def from_context(cls, context: AnalysisContext) -> "_Config":
        raw = context.config
        media_root = raw.get("media_root")
        if media_root is not None:
            if not isinstance(media_root, (str, Path)):
                raise ValueError("media_root must be a path string or Path")
            text = str(media_root).strip()
            if not text:
                raise ValueError("media_root must not be empty")
            path = Path(text).expanduser()
            if not path.is_absolute():
                raise ValueError("media_root must be an absolute path")
            media_root = path.resolve()
        return cls(
            media_root=media_root,
            phash_threshold=_bounded_int(raw, "phash_threshold", 10, 0, 63),
            max_candidate_pairs=_bounded_int(raw, "max_candidate_pairs", 1000, 1, 100_000),
            max_rejected_pairs=_bounded_int(raw, "max_rejected_pairs", 1000, 1, 100_000),
            max_near_groups=_bounded_int(raw, "max_near_groups", 5000, 1, 100_000),
            max_frames=_bounded_int(raw, "max_frames", 5, 2, 10),
            max_clusters=_bounded_int(raw, "max_clusters", 1000, 1, 100_000),
            max_member_ids=_bounded_int(raw, "max_member_ids", 1000, 1, 100_000),
            max_evidence_ids=_bounded_int(raw, "max_evidence_ids", 5000, 1, 100_000),
        )


def _bounded_int(raw: Mapping[str, Any], key: str, default: int, minimum: int, maximum: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{key} must be an integer between {minimum} and {maximum}")
    return value


def _normalize_sha256(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if len(normalized) != 64 or any(character not in "0123456789abcdef" for character in normalized):
        return None
    return normalized


@dataclass(frozen=True)
class _Occurrence:
    evidence_id: str
    kind: str
    caption: str
    sender: str
    sent_at: datetime
    content_hash: str
    file_path: Path | None
    dimensions: tuple[int, int] | None
    frame_count: int | None
    is_animated: bool | None
    top_evidence_id: str
    top_sender: str


@dataclass(frozen=True)
class _Owner:
    evidence_id: str
    text: str
    sender: str
    sent_at: datetime
    kind: str
    refs: tuple[MediaRef, ...]
    children: tuple[ForwardChild, ...]
    top_evidence_id: str
    top_sender: str


@dataclass(frozen=True)
class _FrameFingerprint:
    phash: int
    flat_luma: float | None


@dataclass(frozen=True)
class _Signature:
    dimensions: tuple[int, int]
    frame_count: int
    frames: tuple[_FrameFingerprint, ...]
    duration_ms: int | None


_KIND_STAT_KEYS = (
    "media_refs",
    "eligible",
    "analyzed",
    "thumbnail",
    "unsupported_kind",
    "missing",
    "unsupported",
    "failed",
    "not_requested",
    "no_path",
    "outside_root",
    "read_error",
    "invalid_hash",
    "hash_mismatch",
    "exact_occurrences",
    "template_occurrences",
)


def _new_kind_stats() -> dict[str, int]:
    return {key: 0 for key in _KIND_STAT_KEYS}


def _normalized_caption(text: str) -> str:
    normalized = " ".join(unicodedata.normalize("NFKC", str(text or "")).split())
    if normalized in _PLACEHOLDER_CAPTIONS:
        return ""
    return normalized


def _is_image_ref(ref: MediaRef, owner_kind: str) -> bool:
    if ref.kind in _IMAGE_KINDS:
        return True
    return (
        owner_kind in _IMAGE_KINDS
        and ref.role is MediaRole.main
        and (ref.mime or "").lower().startswith("image/")
    )


def _dct63(data: bytes) -> int:
    """Compute 63-bit AC DCT hash from 32x32 grayscale row-major values."""
    c1_0, c1_1, c1_2, c1_3, c1_4, c1_5, c1_6, c1_7, c1_8, c1_9, c1_10, c1_11, c1_12, c1_13, c1_14, c1_15 = _C1
    c2_0, c2_1, c2_2, c2_3, c2_4, c2_5, c2_6, c2_7 = _C2
    c3_0, c3_1, c3_2, c3_3, c3_4, c3_5, c3_6, c3_7, c3_8, c3_9, c3_10, c3_11, c3_12, c3_13, c3_14, c3_15 = _C3
    c4_0, c4_1, c4_2, c4_3 = _C4
    c5_0, c5_1, c5_2, c5_3, c5_4, c5_5, c5_6, c5_7, c5_8, c5_9, c5_10, c5_11, c5_12, c5_13, c5_14, c5_15 = _C5
    c6_0, c6_1, c6_2, c6_3, c6_4, c6_5, c6_6, c6_7 = _C6
    c7_0, c7_1, c7_2, c7_3, c7_4, c7_5, c7_6, c7_7, c7_8, c7_9, c7_10, c7_11, c7_12, c7_13, c7_14, c7_15 = _C7

    px = _UNPACK_1024(data)
    r0 = [0.0] * 32
    r1 = [0.0] * 32
    r2 = [0.0] * 32
    r3 = [0.0] * 32
    r4 = [0.0] * 32
    r5 = [0.0] * 32
    r6 = [0.0] * 32
    r7 = [0.0] * 32

    off = 0
    for y in range(32):
        (
            x0, x1, x2, x3, x4, x5, x6, x7,
            x8, x9, x10, x11, x12, x13, x14, x15,
            x16, x17, x18, x19, x20, x21, x22, x23,
            x24, x25, x26, x27, x28, x29, x30, x31,
        ) = px[off:off + 32]
        off += 32

        e0 = x0 + x31; o0 = x0 - x31
        e1 = x1 + x30; o1 = x1 - x30
        e2 = x2 + x29; o2 = x2 - x29
        e3 = x3 + x28; o3 = x3 - x28
        e4 = x4 + x27; o4 = x4 - x27
        e5 = x5 + x26; o5 = x5 - x26
        e6 = x6 + x25; o6 = x6 - x25
        e7 = x7 + x24; o7 = x7 - x24
        e8 = x8 + x23; o8 = x8 - x23
        e9 = x9 + x22; o9 = x9 - x22
        e10 = x10 + x21; o10 = x10 - x21
        e11 = x11 + x20; o11 = x11 - x20
        e12 = x12 + x19; o12 = x12 - x19
        e13 = x13 + x18; o13 = x13 - x18
        e14 = x14 + x17; o14 = x14 - x17
        e15 = x15 + x16; o15 = x15 - x16

        ee0 = e0 + e15; eo0 = e0 - e15
        ee1 = e1 + e14; eo1 = e1 - e14
        ee2 = e2 + e13; eo2 = e2 - e13
        ee3 = e3 + e12; eo3 = e3 - e12
        ee4 = e4 + e11; eo4 = e4 - e11
        ee5 = e5 + e10; eo5 = e5 - e10
        ee6 = e6 + e9;  eo6 = e6 - e9
        ee7 = e7 + e8;  eo7 = e7 - e8

        r0[y] = ee0 + ee1 + ee2 + ee3 + ee4 + ee5 + ee6 + ee7
        r2[y] = (
            eo0 * c2_0 + eo1 * c2_1 + eo2 * c2_2 + eo3 * c2_3
            + eo4 * c2_4 + eo5 * c2_5 + eo6 * c2_6 + eo7 * c2_7
        )
        r4[y] = (
            (ee0 - ee7) * c4_0 + (ee1 - ee6) * c4_1
            + (ee2 - ee5) * c4_2 + (ee3 - ee4) * c4_3
        )
        r6[y] = (
            eo0 * c6_0 + eo1 * c6_1 + eo2 * c6_2 + eo3 * c6_3
            + eo4 * c6_4 + eo5 * c6_5 + eo6 * c6_6 + eo7 * c6_7
        )
        r1[y] = (
            o0 * c1_0 + o1 * c1_1 + o2 * c1_2 + o3 * c1_3
            + o4 * c1_4 + o5 * c1_5 + o6 * c1_6 + o7 * c1_7
            + o8 * c1_8 + o9 * c1_9 + o10 * c1_10 + o11 * c1_11
            + o12 * c1_12 + o13 * c1_13 + o14 * c1_14 + o15 * c1_15
        )
        r3[y] = (
            o0 * c3_0 + o1 * c3_1 + o2 * c3_2 + o3 * c3_3
            + o4 * c3_4 + o5 * c3_5 + o6 * c3_6 + o7 * c3_7
            + o8 * c3_8 + o9 * c3_9 + o10 * c3_10 + o11 * c3_11
            + o12 * c3_12 + o13 * c3_13 + o14 * c3_14 + o15 * c3_15
        )
        r5[y] = (
            o0 * c5_0 + o1 * c5_1 + o2 * c5_2 + o3 * c5_3
            + o4 * c5_4 + o5 * c5_5 + o6 * c5_6 + o7 * c5_7
            + o8 * c5_8 + o9 * c5_9 + o10 * c5_10 + o11 * c5_11
            + o12 * c5_12 + o13 * c5_13 + o14 * c5_14 + o15 * c5_15
        )
        r7[y] = (
            o0 * c7_0 + o1 * c7_1 + o2 * c7_2 + o3 * c7_3
            + o4 * c7_4 + o5 * c7_5 + o6 * c7_6 + o7 * c7_7
            + o8 * c7_8 + o9 * c7_9 + o10 * c7_10 + o11 * c7_11
            + o12 * c7_12 + o13 * c7_13 + o14 * c7_14 + o15 * c7_15
        )

    coefficients: list[float] = [0.0] * 63
    idx = 0
    for u, col in enumerate((r0, r1, r2, r3, r4, r5, r6, r7)):
        (
            x0, x1, x2, x3, x4, x5, x6, x7,
            x8, x9, x10, x11, x12, x13, x14, x15,
            x16, x17, x18, x19, x20, x21, x22, x23,
            x24, x25, x26, x27, x28, x29, x30, x31,
        ) = col
        e0 = x0 + x31; o0 = x0 - x31
        e1 = x1 + x30; o1 = x1 - x30
        e2 = x2 + x29; o2 = x2 - x29
        e3 = x3 + x28; o3 = x3 - x28
        e4 = x4 + x27; o4 = x4 - x27
        e5 = x5 + x26; o5 = x5 - x26
        e6 = x6 + x25; o6 = x6 - x25
        e7 = x7 + x24; o7 = x7 - x24
        e8 = x8 + x23; o8 = x8 - x23
        e9 = x9 + x22; o9 = x9 - x22
        e10 = x10 + x21; o10 = x10 - x21
        e11 = x11 + x20; o11 = x11 - x20
        e12 = x12 + x19; o12 = x12 - x19
        e13 = x13 + x18; o13 = x13 - x18
        e14 = x14 + x17; o14 = x14 - x17
        e15 = x15 + x16; o15 = x15 - x16

        ee0 = e0 + e15; eo0 = e0 - e15
        ee1 = e1 + e14; eo1 = e1 - e14
        ee2 = e2 + e13; eo2 = e2 - e13
        ee3 = e3 + e12; eo3 = e3 - e12
        ee4 = e4 + e11; eo4 = e4 - e11
        ee5 = e5 + e10; eo5 = e5 - e10
        ee6 = e6 + e9;  eo6 = e6 - e9
        ee7 = e7 + e8;  eo7 = e7 - e8

        if u:
            coefficients[idx] = ee0 + ee1 + ee2 + ee3 + ee4 + ee5 + ee6 + ee7
            idx += 1
        coefficients[idx] = (
            o0 * c1_0 + o1 * c1_1 + o2 * c1_2 + o3 * c1_3
            + o4 * c1_4 + o5 * c1_5 + o6 * c1_6 + o7 * c1_7
            + o8 * c1_8 + o9 * c1_9 + o10 * c1_10 + o11 * c1_11
            + o12 * c1_12 + o13 * c1_13 + o14 * c1_14 + o15 * c1_15
        )
        coefficients[idx + 1] = (
            eo0 * c2_0 + eo1 * c2_1 + eo2 * c2_2 + eo3 * c2_3
            + eo4 * c2_4 + eo5 * c2_5 + eo6 * c2_6 + eo7 * c2_7
        )
        coefficients[idx + 2] = (
            o0 * c3_0 + o1 * c3_1 + o2 * c3_2 + o3 * c3_3
            + o4 * c3_4 + o5 * c3_5 + o6 * c3_6 + o7 * c3_7
            + o8 * c3_8 + o9 * c3_9 + o10 * c3_10 + o11 * c3_11
            + o12 * c3_12 + o13 * c3_13 + o14 * c3_14 + o15 * c3_15
        )
        coefficients[idx + 3] = (
            (ee0 - ee7) * c4_0 + (ee1 - ee6) * c4_1
            + (ee2 - ee5) * c4_2 + (ee3 - ee4) * c4_3
        )
        coefficients[idx + 4] = (
            o0 * c5_0 + o1 * c5_1 + o2 * c5_2 + o3 * c5_3
            + o4 * c5_4 + o5 * c5_5 + o6 * c5_6 + o7 * c5_7
            + o8 * c5_8 + o9 * c5_9 + o10 * c5_10 + o11 * c5_11
            + o12 * c5_12 + o13 * c5_13 + o14 * c5_14 + o15 * c5_15
        )
        coefficients[idx + 5] = (
            eo0 * c6_0 + eo1 * c6_1 + eo2 * c6_2 + eo3 * c6_3
            + eo4 * c6_4 + eo5 * c6_5 + eo6 * c6_6 + eo7 * c6_7
        )
        coefficients[idx + 6] = (
            o0 * c7_0 + o1 * c7_1 + o2 * c7_2 + o3 * c7_3
            + o4 * c7_4 + o5 * c7_5 + o6 * c7_6 + o7 * c7_7
            + o8 * c7_8 + o9 * c7_9 + o10 * c7_10 + o11 * c7_11
            + o12 * c7_12 + o13 * c7_13 + o14 * c7_14 + o15 * c7_15
        )
        idx += 7

    threshold = sorted(coefficients)[31]
    bits = 0
    for value in coefficients:
        bits = (bits << 1) | (1 if value > threshold else 0)
    return bits


def _palette_to_gray(image: Image.Image) -> Image.Image | None:
    palette = image.getpalette()
    if not palette:
        return None
    step = 4 if (image.palette is not None and image.palette.mode == "RGBA") else 3
    n_colors = min(256, len(palette) // step)
    trans = image.info.get("transparency")
    lut = [0] * 256
    if step == 4:
        trans_int = trans if isinstance(trans, int) else -1
        for idx in range(n_colors):
            base = idx << 2
            a = 0 if idx == trans_int else palette[base + 3]
            if a == 0:
                lut[idx] = 255
            else:
                l_val = (palette[base] * 19595 + palette[base + 1] * 38470 + palette[base + 2] * 7471 + 0x8000) >> 16
                lut[idx] = l_val if a == 255 else (l_val * a + 255 * (255 - a) + 127) // 255
    elif isinstance(trans, int):
        for idx in range(n_colors):
            if idx == trans:
                lut[idx] = 255
            else:
                base = idx * 3
                lut[idx] = (palette[base] * 19595 + palette[base + 1] * 38470 + palette[base + 2] * 7471 + 0x8000) >> 16
    elif isinstance(trans, (bytes, bytearray)):
        tlen = len(trans)
        for idx in range(n_colors):
            a = trans[idx] if idx < tlen else 255
            if a == 0:
                lut[idx] = 255
            else:
                base = idx * 3
                l_val = (palette[base] * 19595 + palette[base + 1] * 38470 + palette[base + 2] * 7471 + 0x8000) >> 16
                lut[idx] = l_val if a == 255 else (l_val * a + 255 * (255 - a) + 127) // 255
    else:
        for idx in range(n_colors):
            base = idx * 3
            lut[idx] = (palette[base] * 19595 + palette[base + 1] * 38470 + palette[base + 2] * 7471 + 0x8000) >> 16
    return image.point(lut, mode="L")


def _rgba_to_gray32(rgba: Image.Image) -> Image.Image:
    pre = rgba.convert("RGBa")
    if pre.size != (_DCT_SIZE, _DCT_SIZE):
        pre = pre.resize((_DCT_SIZE, _DCT_SIZE), Image.Resampling.LANCZOS, reducing_gap=3.0)
    r, g, b, a = pre.split()
    l_pre = Image.merge("RGB", (r, g, b)).convert("L")
    return ImageChops.add(l_pre, ImageChops.invert(a))


def _to_gray32(image: Image.Image) -> Image.Image:
    width, height = image.size
    mode = image.mode
    if mode == "L":
        if width == _DCT_SIZE and height == _DCT_SIZE:
            return image
        return image.resize((_DCT_SIZE, _DCT_SIZE), Image.Resampling.LANCZOS, reducing_gap=3.0)
    if mode == "RGB" and width * height > 150_000 and width >= 192 and height >= 192:
        return image.resize((_DCT_SIZE, _DCT_SIZE), Image.Resampling.LANCZOS, reducing_gap=3.0).convert("L")
    gray = image.convert("L")
    if width == _DCT_SIZE and height == _DCT_SIZE:
        return gray
    return gray.resize((_DCT_SIZE, _DCT_SIZE), Image.Resampling.LANCZOS, reducing_gap=3.0)


def _gray_for_phash(image: Image.Image, *, transpose: Image.Transpose | None = None) -> Image.Image:
    """Prepare the normalized thumbnail shared by hash and flat-fill comparison."""
    mode = image.mode
    if mode == "RGBA":
        gray = _rgba_to_gray32(image)
    elif mode == "LA":
        pre = image.convert("La")
        if pre.size != (_DCT_SIZE, _DCT_SIZE):
            pre = pre.resize((_DCT_SIZE, _DCT_SIZE), Image.Resampling.LANCZOS, reducing_gap=3.0)
        l_band, a_band = pre.split()
        gray = ImageChops.add(l_band, ImageChops.invert(a_band))
    elif mode == "P" and ("transparency" in image.info or (image.palette is not None and image.palette.mode == "RGBA")):
        pal_gray = _palette_to_gray(image)
        if pal_gray is not None:
            gray = (
                pal_gray
                if pal_gray.size == (_DCT_SIZE, _DCT_SIZE)
                else pal_gray.resize((_DCT_SIZE, _DCT_SIZE), Image.Resampling.LANCZOS, reducing_gap=3.0)
            )
        else:
            gray = _rgba_to_gray32(image.convert("RGBA"))
    elif "transparency" in image.info:
        gray = _rgba_to_gray32(image.convert("RGBA"))
    else:
        gray = _to_gray32(image)
    if transpose is not None:
        gray = gray.transpose(transpose)
    return gray


def _phash(image: Image.Image, *, transpose: Image.Transpose | None = None) -> int:
    """Return a 63-bit DCT perceptual hash for a decoded image."""
    return _dct63(_gray_for_phash(image, transpose=transpose).tobytes())


def _frame_fingerprint(
    image: Image.Image, *, transpose: Image.Transpose | None = None,
) -> _FrameFingerprint:
    gray = _gray_for_phash(image, transpose=transpose)
    lo, hi = gray.getextrema()
    flat_luma = (lo + hi) / 2 if hi - lo <= _FLAT_LUMA_RANGE else None
    return _FrameFingerprint(_dct63(gray.tobytes()), flat_luma)


def _sample_indices(frame_count: int, limit: int) -> tuple[int, ...]:
    if frame_count <= limit:
        return tuple(range(frame_count))
    if limit == 1:
        return (0,)
    return tuple(sorted({round(index * (frame_count - 1) / (limit - 1)) for index in range(limit)}))


def _load_signature(path: Path, *, max_frames: int) -> _Signature | None:
    try:
        if path.stat().st_size > MAX_MEDIA_FILE_BYTES:
            return None
        with Image.open(path, formats=_SUPPORTED_IMAGE_FORMATS) as opened:
            fmt = (opened.format or "").upper()
            if fmt not in SUPPORTED_IMAGE_FORMATS:
                return None
            width, height = opened.size
            if width <= 0 or height <= 0:
                return None
            frame_count = int(getattr(opened, "n_frames", 1))
            if not 1 <= frame_count <= MAX_IMAGE_FRAMES:
                return None
            if width * height * frame_count > MAX_IMAGE_TOTAL_PIXELS:
                return None
            if frame_count == 1:
                if fmt == "TIFF":
                    # TiffImageFile auto-rotates size on open and pixels/tag 274 during load().
                    opened.load()
                    width, height = opened.size
                    orientation = opened.getexif().get(_EXIF_ORIENTATION_TAG, 1)
                elif fmt in _EXIF_FORMATS:
                    orientation = opened.getexif().get(_EXIF_ORIENTATION_TAG, 1)
                else:
                    orientation = 1
                dimensions = (height, width) if orientation in _EXIF_SWAP_DIMENSIONS else (width, height)
                method = _EXIF_TRANSPOSE_METHODS.get(orientation)
                if fmt == "JPEG":
                    opened.draft("L", (128, 128))
                return _Signature(dimensions, 1, (_frame_fingerprint(opened, transpose=method),), None)
            samples = set(_sample_indices(frame_count, max_frames))
            fingerprints: list[_FrameFingerprint] = []
            duration_ms = 0
            if fmt == "GIF":
                full_box = (0, 0, width, height)
                can_skip_disposal = 0 in samples
                last_sample = max(samples) if samples else -1
                for index in range(frame_count):
                    opened.seek(index)
                    duration_ms += int(opened.info.get("duration", 0) or 0)
                    if index in samples:
                        opened.load()
                        fingerprints.append(_frame_fingerprint(opened))
                    elif index > last_sample or (
                        can_skip_disposal
                        and index >= 1
                        and getattr(opened, "disposal_method", 0) == 2
                        and getattr(opened, "dispose_extent", None) == full_box
                    ):
                        opened.tile = []
            else:
                for index in range(frame_count):
                    opened.seek(index)
                    # Pillow WebP exposes duration only after the frame is loaded.
                    opened.load()
                    duration_ms += int(opened.info.get("duration", 0) or 0)
                    if index in samples:
                        fingerprints.append(_frame_fingerprint(opened))
            return _Signature((width, height), frame_count, tuple(fingerprints), duration_ms)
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
        return None


def _aspect_delta(left: tuple[int, int], right: tuple[int, int]) -> float:
    if left[0] <= 0 or left[1] <= 0 or right[0] <= 0 or right[1] <= 0:
        return float("inf")
    left_ratio = left[0] / left[1]
    right_ratio = right[0] / right[1]
    return abs(left_ratio - right_ratio) / max(left_ratio, right_ratio)


def _duration_delta(left: int | None, right: int | None) -> float:
    if left is None or right is None:
        return 0.0
    return abs(left - right) / max(1, max(left, right))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _group_hint(group: list[_Occurrence]) -> _Occurrence:
    return next((item for item in group if item.dimensions is not None), group[0])


def _hint_reason(left: _Occurrence, right: _Occurrence) -> str | None:
    left_animated = left.frame_count > 1 if left.frame_count is not None else left.is_animated
    right_animated = right.frame_count > 1 if right.frame_count is not None else right.is_animated
    if left_animated is not None and right_animated is not None and left_animated != right_animated:
        return "animation"
    if (
        left.frame_count is not None
        and right.frame_count is not None
        and left.frame_count != right.frame_count
    ):
        return "frame_count"
    if left.dimensions is not None and right.dimensions is not None:
        if _aspect_delta(left.dimensions, right.dimensions) > _MAX_ASPECT_DELTA:
            return "aspect"
    return None


def _iter_media(snapshot: Snapshot) -> tuple[list[_Owner], int]:
    """Return media owners in document order and the total ref count."""
    owners: list[_Owner] = []
    total_refs = 0
    stack = [
        _Owner(
            evidence_id=message.message_id,
            text=message.text,
            sender=message.sender_pseudonym,
            sent_at=message.sent_at,
            kind=message.kind,
            refs=message.media_refs,
            children=message.forward_children,
            top_evidence_id=message.message_id,
            top_sender=message.sender_pseudonym,
        )
        for message in reversed(snapshot.messages)
    ]
    while stack:
        owner = stack.pop()
        owners.append(owner)
        total_refs += len(owner.refs)
        for child in reversed(owner.children):
            stack.append(_Owner(
                evidence_id=child.child_id,
                text=child.text,
                sender=child.sender_pseudonym,
                sent_at=child.sent_at or owner.sent_at,
                kind=child.kind,
                refs=child.media_refs,
                children=child.forward_children,
                top_evidence_id=owner.top_evidence_id,
                top_sender=owner.top_sender,
            ))
    return owners, total_refs


class MediaDuplicateAnalyzer(Analyzer):
    """Exact and near duplicate detection for local image, GIF and sticker bytes."""

    analyzer_id = "media.duplicates"
    version = "3"
    supported_message_types = frozenset()
    estimated_workload = 4

    def run(
        self,
        snapshot: Snapshot,
        context: AnalysisContext,
        cancellation: Cancellation,
        progress: ProgressReporter,
    ) -> AnalysisResult:
        config = _Config.from_context(context)
        owners, total_refs = _iter_media(snapshot)
        excluded = {
            "thumbnail": 0,
            "unsupported_kind": 0,
            "missing": 0,
            "unsupported": 0,
            "failed": 0,
            "not_requested": 0,
            "no_path": 0,
            "outside_root": 0,
            "read_error": 0,
            "invalid_hash": 0,
        }
        by_kind: dict[str, dict[str, int]] = {}
        occurrences: list[_Occurrence] = []
        analyzed_evidence: set[str] = set()
        eligible = 0
        near_ready = 0
        hash_mismatches = 0

        for index, owner in enumerate(owners):
            cancellation.check()
            if index % 64 == 0 and total_refs:
                progress(min(0.5, 0.5 * index / max(1, len(owners))), "scanning media")
            for ref in owner.refs:
                kind_stats = by_kind.setdefault(str(ref.kind), _new_kind_stats())
                kind_stats["media_refs"] += 1
                if not _is_image_ref(ref, owner.kind):
                    excluded["unsupported_kind"] += 1
                    kind_stats["unsupported_kind"] += 1
                    continue
                if ref.role is MediaRole.thumbnail or ref.quality is MediaQuality.thumbnail:
                    excluded["thumbnail"] += 1
                    kind_stats["thumbnail"] += 1
                    continue
                eligible += 1
                kind_stats["eligible"] += 1
                if ref.status is not MediaStatus.readable:
                    key = ref.status.value if ref.status.value in excluded else "failed"
                    excluded[key] += 1
                    kind_stats[key] += 1
                    continue

                raw_content_hash = ref.content_hash
                content_hash = _normalize_sha256(raw_content_hash)
                invalid_hash = raw_content_hash is not None and content_hash is None
                relative_path = ref.relative_path
                readable_path: Path | None = None
                if relative_path is not None:
                    if config.media_root is None:
                        # Exact grouping can still use a valid snapshot hash without reading bytes.
                        if content_hash is None:
                            key = "invalid_hash" if invalid_hash else "no_path"
                            excluded[key] += 1
                            kind_stats[key] += 1
                            continue
                    else:
                        readable_path = resolve_safe_path(config.media_root, relative_path)
                        if readable_path is None:
                            excluded["outside_root"] += 1
                            kind_stats["outside_root"] += 1
                            continue
                        try:
                            if not readable_path.is_file():
                                excluded["missing"] += 1
                                kind_stats["missing"] += 1
                                continue
                            if readable_path.stat().st_size > MAX_MEDIA_FILE_BYTES:
                                excluded["read_error"] += 1
                                kind_stats["read_error"] += 1
                                continue
                            actual_hash = _sha256_file(readable_path)
                            if content_hash is not None and content_hash != actual_hash:
                                hash_mismatches += 1
                                kind_stats["hash_mismatch"] += 1
                            content_hash = actual_hash
                        except OSError:
                            excluded["read_error"] += 1
                            kind_stats["read_error"] += 1
                            continue
                if content_hash is None:
                    key = "invalid_hash" if invalid_hash else "no_path"
                    excluded[key] += 1
                    kind_stats[key] += 1
                    continue

                analyzed_evidence.add(owner.evidence_id)
                kind_stats["analyzed"] += 1
                occurrences.append(_Occurrence(
                    evidence_id=owner.evidence_id,
                    kind=ref.kind,
                    caption=_normalized_caption(owner.text),
                    sender=owner.sender,
                    sent_at=owner.sent_at,
                    content_hash=str(content_hash).lower(),
                    file_path=readable_path,
                    dimensions=ref.dimensions,
                    frame_count=ref.frame_count,
                    is_animated=ref.is_animated,
                    top_evidence_id=owner.top_evidence_id,
                    top_sender=owner.top_sender,
                ))
                if readable_path is not None:
                    near_ready += 1

        progress(0.6, "grouping exact media")
        groups: dict[str, list[_Occurrence]] = {}
        for occurrence in occurrences:
            groups.setdefault(occurrence.content_hash, []).append(occurrence)

        clusters: list[dict[str, Any]] = []
        clusters_truncated = 0
        exact_cluster_count = 0
        template_cluster_count = 0
        exact_occurrences = 0
        template_occurrences = 0
        confirmed_duplicates = 0
        repeat_seen: set[tuple[str, str]] = set()
        repeat_counts: dict[str, int] = {}
        repeat_samples: dict[str, list[str]] = {}
        repeat_top_ids: dict[str, list[str]] = {}
        for content_hash, group in sorted(groups.items()):
            if len(group) < 2:
                continue
            group = sorted(group, key=lambda item: (item.sent_at, item.evidence_id))
            caption_variant_count = len({item.caption for item in group})
            relation = (
                "same_meme_template"
                if caption_variant_count > 1
                else "exact_duplicate"
            )
            prefix = "template" if relation == "same_meme_template" else "exact"
            if relation == "same_meme_template":
                template_cluster_count += 1
                template_occurrences += len(group)
            else:
                exact_cluster_count += 1
                exact_occurrences += len(group)
                confirmed_duplicates += len(group) - 1
                for item in group[1:]:
                    sender = item.top_sender
                    if not sender or sender == "system":
                        continue
                    dedup = (sender, item.top_evidence_id)
                    if dedup in repeat_seen:
                        continue
                    repeat_seen.add(dedup)
                    repeat_counts[sender] = repeat_counts.get(sender, 0) + 1
                    top_bucket = repeat_top_ids.setdefault(sender, [])
                    if len(top_bucket) < 500:
                        top_bucket.append(item.top_evidence_id)
                    bucket = repeat_samples.setdefault(sender, [])
                    if item.evidence_id not in bucket and len(bucket) < 8:
                        bucket.append(item.evidence_id)
            for item in group:
                kind_stats = by_kind.setdefault(item.kind, _new_kind_stats())
                key = "template_occurrences" if relation == "same_meme_template" else "exact_occurrences"
                kind_stats[key] += 1
            if len(clusters) >= config.max_clusters:
                clusters_truncated += 1
                continue
            evidence_ids = sorted({item.evidence_id for item in group})
            member_ids_truncated = len(evidence_ids) > config.max_member_ids
            clusters.append({
                "cluster_id": f"{prefix}:{content_hash}",
                "relation": relation,
                "representative_evidence_id": group[0].evidence_id,
                "member_evidence_ids": evidence_ids[:config.max_member_ids],
                "member_ids_truncated": member_ids_truncated,
                "occurrence_count": len(group),
                "unique_sender_count": len({item.sender for item in group}),
                "first_seen": _iso(group[0].sent_at),
                "last_seen": _iso(group[-1].sent_at),
                "media_kinds": sorted({item.kind for item in group}),
                "caption_variant_count": caption_variant_count,
                "caption_changed": caption_variant_count > 1,
                "content_hash": content_hash,
            })

        diagnostics: list[str] = []
        if hash_mismatches:
            diagnostics.append(f"content_hash_mismatch:{hash_mismatches}")
        candidates: list[dict[str, Any]] = []
        signatures: dict[str, _Signature] = {}
        rejected: list[dict[str, Any]] = []
        rejected_truncated = False
        near_excluded = {
            "no_signature": 0,
            "animation": 0,
            "frame_count": 0,
            "aspect": 0,
            "duration": 0,
            "visual_distance": 0,
            "flat_luma": 0,
        }
        pairs_compared = 0
        pair_limit_reached = False
        near_detection = "enabled"

        def add_rejected(
            reason: str,
            left_hash: str,
            right_hash: str,
            **details: Any,
        ) -> None:
            nonlocal rejected_truncated
            if len(rejected) >= config.max_rejected_pairs:
                rejected_truncated = True
                return
            left_group = groups[left_hash]
            right_group = groups[right_hash]
            left_rep = min(left_group, key=lambda item: (item.sent_at, item.evidence_id))
            right_rep = min(right_group, key=lambda item: (item.sent_at, item.evidence_id))
            rejected.append({
                "left_group_id": f"media:{left_hash}",
                "right_group_id": f"media:{right_hash}",
                "left_evidence_id": left_rep.evidence_id,
                "right_evidence_id": right_rep.evidence_id,
                "reason": reason,
                **details,
            })

        if config.media_root is None:
            near_detection = "skipped:media_root_missing"
            diagnostics.append("near_detection_skipped:media_root_missing")
        elif not config.media_root.is_dir():
            near_detection = "skipped:media_root_not_directory"
            diagnostics.append("near_detection_skipped:media_root_not_directory")
        elif len(groups) > config.max_near_groups:
            near_detection = "skipped:too_many_media_groups"
            diagnostics.append("near_detection_skipped:too_many_media_groups")
        elif not occurrences:
            near_detection = "empty"
        else:
            progress(0.7, "prefiltering media")
            ordered_hashes = sorted(groups)
            candidate_pairs: list[tuple[str, str]] = []
            stop = False
            for left_index, left_hash in enumerate(ordered_hashes):
                if stop:
                    break
                for right_index in range(left_index + 1, len(ordered_hashes)):
                    if pairs_compared >= config.max_candidate_pairs:
                        pair_limit_reached = True
                        stop = True
                        break
                    pairs_compared += 1
                    cancellation.check()
                    right_hash = ordered_hashes[right_index]
                    reason = _hint_reason(
                        _group_hint(groups[left_hash]),
                        _group_hint(groups[right_hash]),
                    )
                    if reason is not None:
                        near_excluded[reason] += 1
                        add_rejected(reason, left_hash, right_hash)
                        continue
                    candidate_pairs.append((left_hash, right_hash))

            progress(0.8, "hashing media")
            needed_hashes = sorted({
                content_hash
                for pair in candidate_pairs
                for content_hash in pair
            })
            for content_hash in needed_hashes:
                cancellation.check()
                ordered = sorted(groups[content_hash], key=lambda item: (item.sent_at, item.evidence_id))
                occurrence = next((item for item in ordered if item.file_path), None)
                signature = (
                    _load_signature(occurrence.file_path, max_frames=config.max_frames)
                    if occurrence is not None and occurrence.file_path is not None
                    else None
                )
                if signature is None:
                    near_excluded["no_signature"] += 1
                    for pair in candidate_pairs:
                        if content_hash in pair:
                            add_rejected("signature_unavailable", *pair)
                else:
                    signatures[content_hash] = signature

            progress(0.85, "comparing media")
            for left_hash, right_hash in candidate_pairs:
                left = signatures.get(left_hash)
                right = signatures.get(right_hash)
                if left is None or right is None:
                    continue
                cancellation.check()
                if (left.frame_count > 1) != (right.frame_count > 1):
                    near_excluded["animation"] += 1
                    add_rejected("animation", left_hash, right_hash)
                    continue
                if left.frame_count != right.frame_count:
                    near_excluded["frame_count"] += 1
                    add_rejected("frame_count", left_hash, right_hash)
                    continue
                aspect_delta = _aspect_delta(left.dimensions, right.dimensions)
                if aspect_delta > _MAX_ASPECT_DELTA:
                    near_excluded["aspect"] += 1
                    add_rejected("aspect", left_hash, right_hash)
                    continue
                duration_delta = _duration_delta(left.duration_ms, right.duration_ms)
                if duration_delta > _MAX_DURATION_DELTA:
                    near_excluded["duration"] += 1
                    add_rejected("duration", left_hash, right_hash)
                    continue
                distance = max(
                    (left_frame.phash ^ right_frame.phash).bit_count()
                    for left_frame, right_frame in zip(left.frames, right.frames)
                )
                if distance > config.phash_threshold:
                    near_excluded["visual_distance"] += 1
                    add_rejected(
                        "visual_distance",
                        left_hash,
                        right_hash,
                        hamming_distance=distance,
                        aspect_delta=round(aspect_delta, 4),
                        duration_delta=round(duration_delta, 4),
                        frame_count=[left.frame_count, right.frame_count],
                    )
                    continue
                flat_luma_delta = max(
                    (
                        abs(left_frame.flat_luma - right_frame.flat_luma)
                        for left_frame, right_frame in zip(left.frames, right.frames)
                        if left_frame.flat_luma is not None and right_frame.flat_luma is not None
                    ),
                    default=0.0,
                )
                if flat_luma_delta > _MAX_FLAT_LUMA_DELTA:
                    near_excluded["flat_luma"] += 1
                    add_rejected(
                        "flat_luma", left_hash, right_hash,
                        hamming_distance=distance,
                        flat_luma_delta=flat_luma_delta,
                    )
                    continue
                left_group = groups[left_hash]
                right_group = groups[right_hash]
                captions_changed = {item.caption for item in left_group} != {
                    item.caption for item in right_group
                }
                if captions_changed:
                    relation = "same_meme_template"
                    reason = "caption_changed"
                elif aspect_delta > _UNCERTAIN_ASPECT_DELTA:
                    relation = "uncertain"
                    reason = "aspect_changed"
                elif duration_delta > _UNCERTAIN_DURATION_DELTA:
                    relation = "uncertain"
                    reason = "duration_changed"
                else:
                    relation = "near_duplicate"
                    reason = None
                left_rep = min(left_group, key=lambda item: (item.sent_at, item.evidence_id))
                right_rep = min(right_group, key=lambda item: (item.sent_at, item.evidence_id))
                candidates.append({
                    "candidate_id": f"near:{left_hash}:{right_hash}",
                    "left_group_id": f"media:{left_hash}",
                    "right_group_id": f"media:{right_hash}",
                    "left_evidence_id": left_rep.evidence_id,
                    "right_evidence_id": right_rep.evidence_id,
                    "left_occurrences": len(left_group),
                    "right_occurrences": len(right_group),
                    "relation": relation,
                    "reason": reason,
                    "hamming_distance": distance,
                    "score": round(1.0 - distance / 63.0, 4),
                    "aspect_delta": round(aspect_delta, 4),
                    "duration_delta": round(duration_delta, 4),
                    "frame_count": [left.frame_count, right.frame_count],
                    "caption_changed": captions_changed,
                })
            if pair_limit_reached:
                diagnostics.append(f"near_pair_limit_reached:{config.max_candidate_pairs}")
                near_detection = "partial"
            if near_excluded["no_signature"]:
                diagnostics.append(f"near_signature_unavailable:{near_excluded['no_signature']}")
                near_detection = "partial"
            if rejected_truncated:
                diagnostics.append(f"near_rejected_truncated:{config.max_rejected_pairs}")
                near_detection = "partial"
            if near_ready < len(occurrences) and near_detection == "enabled":
                near_detection = "partial"

        if clusters_truncated:
            diagnostics.append(f"clusters_truncated:{clusters_truncated}")
        sorted_evidence = sorted(analyzed_evidence)
        evidence_truncated = len(sorted_evidence) > config.max_evidence_ids
        if evidence_truncated:
            diagnostics.append(
                f"evidence_ids_truncated:{len(sorted_evidence) - config.max_evidence_ids}"
            )
        coverage = {
            "top_level_messages": len(snapshot.messages),
            "media_refs_seen": total_refs,
            "eligible": eligible,
            "analyzed": len(occurrences),
            "unique_media_groups": len(groups),
            "exact_clusters": exact_cluster_count,
            "template_clusters": template_cluster_count,
            "clusters_returned": len(clusters),
            "clusters_truncated": clusters_truncated,
            "exact_occurrences": exact_occurrences,
            "template_occurrences": template_occurrences,
            "confirmed_duplicate_occurrences": confirmed_duplicates,
            "hash_mismatch": hash_mismatches,
            "by_kind": by_kind,
            "excluded": excluded,
            "near_detection": near_detection,
            "near_eligible": near_ready,
            "near_signatures": len(signatures),
            "near_pairs_compared": pairs_compared,
            "near_candidates": len(candidates),
            "near_template_candidates": sum(
                1 for candidate in candidates if candidate["relation"] == "same_meme_template"
            ),
            "near_uncertain_candidates": sum(
                1 for candidate in candidates if candidate["relation"] == "uncertain"
            ),
            "near_rejected_returned": len(rejected),
            "near_rejected_truncated": rejected_truncated,
            "near_excluded": near_excluded,
            "evidence_ids_returned": min(len(sorted_evidence), config.max_evidence_ids),
            "evidence_ids_truncated": evidence_truncated,
        }
        repeat_senders = [
            {
                "sender": sender,
                "media_repeats": count,
                "sample_evidence_ids": repeat_samples.get(sender, []),
                "top_evidence_ids": repeat_top_ids.get(sender, []),
            }
            for sender, count in sorted(
                repeat_counts.items(),
                key=lambda item: (-item[1], item[0]),
            )[:50]
        ]
        output = {
            "analyzer": self.analyzer_id,
            "version": self.version,
            "config": {
                "phash_threshold": config.phash_threshold,
                "phash_algorithm": "phash63-dct-8x8-ac",
                "caption_source": "message_text",
                "near_detection": near_detection,
                "media_root_supplied": config.media_root is not None,
                "max_frames": config.max_frames,
                "max_candidate_pairs": config.max_candidate_pairs,
                "max_rejected_pairs": config.max_rejected_pairs,
                "max_near_groups": config.max_near_groups,
                "max_clusters": config.max_clusters,
                "max_member_ids": config.max_member_ids,
                "max_evidence_ids": config.max_evidence_ids,
            },
            "coverage": coverage,
            "clusters": clusters,
            "repeat_senders": repeat_senders,
            "candidates": candidates,
            "rejected": rejected,
        }
        progress(0.95, "finalizing media duplicates")
        return AnalysisResult(
            output=output,
            evidence_ids=tuple(sorted_evidence[:config.max_evidence_ids]),
            diagnostics=tuple(diagnostics),
        )


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()
