"""Read-only cross-platform SQLite archive adapter built on core.data.Archive.

Strictly avoids importing Windows-only or resource-downloading modules
(`core.resources`, `core.service`, `wx4.media`).
"""
from __future__ import annotations

import hashlib
import math
import mimetypes
import os
import re
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterator

from PIL import Image

from core.data import Archive, time_bounds
from wx4 import WECHAT_TIME_ZONE
from wx4.forward import build_forward

from analytics.adapters._moect import link_meta, quote_ref
from analytics.media_limits import (
    IMAGE_EXTENSIONS,
    MAX_IMAGE_FRAMES,
    MAX_IMAGE_TOTAL_PIXELS,
    MAX_MEDIA_FILE_BYTES,
    SUPPORTED_IMAGE_FORMATS,
)
from analytics.models import (
    ForwardChild,
    GroupInfo,
    LocalEvidenceLocator,
    MediaQuality,
    MediaRef,
    MediaRole,
    MediaStatus,
    Message,
    MessageCursor,
    MessagePage,
    Snapshot,
    TimeRange,
)
from analytics.privacy import Pseudonymizer, resolve_safe_path
from analytics.snapshot import MEDIA_KINDS, SnapshotBuilder, make_stable_message_id

OFFLINE_MEDIA_REASON = "offline_sqlite_without_media_store"
ENCRYPTED_DAT_REASON = "encrypted_dat_requires_windows_decrypt"
MEDIA_NOT_FOUND_REASON = "media_file_not_found"
MEDIA_REF_UNAVAILABLE_REASON = "media_reference_unavailable"
NON_IMAGE_MEDIA_REASON = "non_image_media_not_indexed"
TIMEZONE_NAME = WECHAT_TIME_ZONE.tzname(None) or "Asia/Shanghai"
# Positive Unix seconds with room for conversion to Beijing time.
MAX_TIMESTAMP = 253402271999
DEFAULT_MAX_INDEXED_FILES = 50_000
_MAX_INSPECTED_CACHE = 20_000
IMAGE_MEDIA_KINDS = frozenset({"image", "emoji", "sticker"})
_DECODED_MEDIA_SUBDIRS = ("media", "resources", "attach", "msg/attach")
_THUMB_STEM_SUFFIXES = ("_thumb", ".thumb", "_t", ".t")
_HD_STEM_SUFFIXES = ("_hd", ".hd", "_h", ".h")
_THUMB_DIR_NAMES = frozenset({"thumb", "thumbs", "thumbnail", "thumbnails"})
_HEX32_RE = re.compile(r"(?i)(?<![a-f0-9])[a-f0-9]{32}(?![a-f0-9])")
_MEDIA_FILE_RE = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z0-9_.\-\u4e00-\u9fff/\\]{1,256}\."
    r"(?:jpg|jpeg|png|gif|webp|bmp|tif|tiff|dat)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_XML_ATTR_RE = re.compile(
    r"""(?i)\b([a-z0-9_]*md5|filename|file_name|filepath|datname|dataid)\s*=\s*(?:"([^"]{1,512})"|'([^']{1,512})')"""
)
_XML_TAG_RE = re.compile(
    r"""(?i)<(md5|filemd5|fullmd5|thumbfullmd5|filename|file_name|filepath|datname)\b[^>]*>\s*([^<]{1,512})\s*</\1>"""
)


@dataclass(frozen=True)
class _IndexedFile:
    rel_posix: str
    is_thumb: bool
    tier: int


@dataclass(frozen=True)
class _InspectedMedia:
    relative_path: str | None
    mime: str | None
    content_hash: str | None
    dimensions: tuple[int, int] | None
    frame_count: int | None
    is_animated: bool | None
    status: MediaStatus
    reason: str | None


@dataclass(frozen=True)
class _MediaCandidates:
    main_paths: tuple[str, ...]
    main_keys: tuple[str, ...]
    thumb_keys: tuple[str, ...]

    @property
    def has_any(self) -> bool:
        return bool(self.main_paths or self.main_keys or self.thumb_keys)


class _MediaIndex:
    """Lazy, bounded read-only index of plain images and encrypted .dat files."""

    def __init__(self, root: Path, *, max_files: int) -> None:
        self.root = root
        self.plain_by_rel: dict[str, _IndexedFile] = {}
        self.plain_by_name: dict[str, list[_IndexedFile]] = {}
        self.plain_by_stem: dict[str, list[_IndexedFile]] = {}
        self.dat_by_rel: set[str] = set()
        self.dat_by_name: set[str] = set()
        self.dat_by_stem: set[str] = set()
        self.truncated = False
        self._scan(max_files)

    def _scan(self, max_files: int) -> None:
        visited = 0
        for dirpath_str, dirnames, filenames in os.walk(self.root, followlinks=False):
            dirpath = Path(dirpath_str)
            dirnames[:] = sorted(d for d in dirnames if not (dirpath / d).is_symlink())
            for filename in sorted(filenames):
                if visited >= max_files:
                    self.truncated = True
                    break
                visited += 1
                candidate = dirpath / filename
                try:
                    rel_raw = candidate.relative_to(self.root).as_posix()
                except ValueError:
                    continue
                safe_path = resolve_safe_path(self.root, rel_raw)
                if safe_path is None:
                    continue
                try:
                    if not safe_path.is_file():
                        continue
                except OSError:
                    continue

                suffix = candidate.suffix.lower()
                if suffix != ".dat" and suffix not in IMAGE_EXTENSIONS:
                    continue

                stem_lower = candidate.stem.lower()
                name_lower = candidate.name.lower()
                rel_lower = rel_raw.lower()
                base_stem, is_thumb, tier = _classify_stem_and_path(stem_lower, rel_raw)

                if suffix == ".dat":
                    self.dat_by_rel.add(rel_lower)
                    self.dat_by_name.add(name_lower)
                    if stem_lower:
                        self.dat_by_stem.add(stem_lower)
                    if base_stem and base_stem != stem_lower:
                        self.dat_by_stem.add(base_stem)
                    continue

                entry = _IndexedFile(rel_posix=rel_raw, is_thumb=is_thumb, tier=tier)
                self.plain_by_rel[rel_lower] = entry
                self.plain_by_name.setdefault(name_lower, []).append(entry)
                if stem_lower:
                    self.plain_by_stem.setdefault(stem_lower, []).append(entry)
                if base_stem and base_stem != stem_lower:
                    self.plain_by_stem.setdefault(base_stem, []).append(entry)
            if self.truncated:
                break

        for bucket in self.plain_by_name.values():
            bucket.sort(key=lambda item: (item.tier, item.rel_posix))
        for bucket in self.plain_by_stem.values():
            bucket.sort(key=lambda item: (item.tier, item.rel_posix))


def _classify_stem_and_path(stem_lower: str, rel_posix: str) -> tuple[str, bool, int]:
    base = stem_lower
    is_thumb = False
    tier = 1
    for suffix in _THUMB_STEM_SUFFIXES:
        if stem_lower.endswith(suffix) and len(stem_lower) > len(suffix):
            base = stem_lower[: -len(suffix)]
            is_thumb = True
            tier = 2
            break
    else:
        for suffix in _HD_STEM_SUFFIXES:
            if stem_lower.endswith(suffix) and len(stem_lower) > len(suffix):
                base = stem_lower[: -len(suffix)]
                tier = 0
                break

    rel_parts = tuple(part.lower() for part in PurePosixPath(rel_posix).parts[:-1])
    if (
        any(part in _THUMB_DIR_NAMES for part in rel_parts)
        or stem_lower == "thumb"
        or stem_lower.startswith("thumb_")
    ):
        is_thumb = True
        tier = 2
    return base, is_thumb, tier


def _resolve_approved_media_root(
    library: Mapping[str, Any],
    media_root: Path | str | None,
) -> Path | None:
    if media_root is not None:
        if not isinstance(media_root, (str, Path)):
            raise ValueError("media_root must be a path string, Path, or None")
        text = str(media_root).strip()
        if not text:
            raise ValueError("media_root must not be empty")
        candidate = Path(text).expanduser().resolve(strict=False)
        return candidate if candidate.is_dir() else None

    for key in ("media_root", "assets_root"):
        raw_value = library.get(key)
        if isinstance(raw_value, (str, Path)):
            text = str(raw_value).strip()
            if text:
                candidate = Path(text).expanduser().resolve(strict=False)
                if candidate.is_dir():
                    return candidate

    lib_root = Path(library["root"]).expanduser().resolve(strict=False)
    if lib_root.is_dir():
        for subdir in _DECODED_MEDIA_SUBDIRS:
            candidate = resolve_safe_path(lib_root, subdir)
            if candidate is not None and candidate.is_dir():
                return candidate
    return None


def _sha256_file(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _normalize_candidate_path(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().replace("\\", "/")
    if not cleaned or "\x00" in cleaned:
        return None
    cleaned = re.sub(r"^[A-Za-z]:", "", cleaned).lstrip("/")
    if not cleaned:
        return None
    parts = PurePosixPath(cleaned).parts
    if not parts or any(part in ("", ".", "..") or ":" in part for part in parts):
        return None
    return "/".join(parts)


def _extract_media_candidates(raw: dict[str, Any]) -> _MediaCandidates:
    main_paths: list[str] = []
    seen_paths: set[str] = set()
    main_keys: list[str] = []
    seen_main_keys: set[str] = set()
    thumb_keys: list[str] = []
    seen_thumb_keys: set[str] = set()

    def add_main_key(val: Any) -> None:
        if not isinstance(val, str):
            return
        key = val.strip().lower()
        if key and key not in seen_main_keys:
            seen_main_keys.add(key)
            main_keys.append(key)

    def add_thumb_key(val: Any) -> None:
        if not isinstance(val, str):
            return
        key = val.strip().lower()
        if key and key not in seen_thumb_keys:
            seen_thumb_keys.add(key)
            thumb_keys.append(key)

    def add_path(val: Any) -> None:
        norm = _normalize_candidate_path(val)
        if norm is not None:
            lowered = norm.lower()
            if lowered not in seen_paths:
                seen_paths.add(lowered)
                main_paths.append(norm)

    hints = raw.get("_media")
    if isinstance(hints, dict):
        thumb_hint_set = {
            str(item).strip().lower()
            for item in (hints.get("thumbnail_hashes") or ())
            if isinstance(item, str)
        }
        for h in hints.get("main_hashes") or ():
            add_main_key(h)
        for h in hints.get("hashes") or ():
            if isinstance(h, str) and h.strip().lower() not in thumb_hint_set:
                add_main_key(h)
        for h in hints.get("thumbnail_hashes") or ():
            add_thumb_key(h)
        for p in hints.get("paths") or ():
            add_path(p)
    sources: list[Mapping[str, Any]] = [raw]
    extra = raw.get("extra")
    if isinstance(extra, Mapping):
        sources.append(extra)
    media_field = raw.get("media")
    if isinstance(media_field, Mapping):
        sources.append(media_field)
    elif isinstance(media_field, str):
        if _HEX32_RE.fullmatch(media_field.strip()):
            add_main_key(media_field)
        else:
            add_path(media_field)

    for src in sources:
        for key_name in ("md5", "image_md5", "emoji_md5", "fullmd5", "hdmd5"):
            val = src.get(key_name)
            if isinstance(val, str) and val.strip():
                add_main_key(val)
        for key_name in ("thumb_md5", "thumbmd5", "thumbfullmd5"):
            val = src.get(key_name)
            if isinstance(val, str) and val.strip():
                add_thumb_key(val)
        for path_key in ("relative_path", "filepath", "file_name", "filename", "datname", "path", "dataid"):
            add_path(src.get(path_key))

    text_blobs: list[str] = []
    for field_name in ("xml", "content", "_resource_source"):
        val = raw.get(field_name)
        if isinstance(val, str) and val:
            text_blobs.append(val)

    for blob in text_blobs:
        for match in _XML_ATTR_RE.finditer(blob):
            attr_name = match.group(1).lower()
            attr_val = (match.group(2) or match.group(3) or "").strip()
            if not attr_val:
                continue
            if "md5" in attr_name:
                if "thumb" in attr_name:
                    add_thumb_key(attr_val)
                else:
                    add_main_key(attr_val)
            else:
                add_path(attr_val)
        for match in _XML_TAG_RE.finditer(blob):
            tag_name = match.group(1).lower()
            tag_val = match.group(2).strip()
            if not tag_val:
                continue
            if "md5" in tag_name:
                if "thumb" in tag_name:
                    add_thumb_key(tag_val)
                else:
                    add_main_key(tag_val)
            else:
                add_path(tag_val)
        for match in _HEX32_RE.finditer(blob):
            token = match.group(0).lower()
            if token not in seen_thumb_keys:
                add_main_key(token)
        for match in _MEDIA_FILE_RE.finditer(blob):
            add_path(match.group(0))

    filtered_thumb_keys = tuple(k for k in thumb_keys if k not in seen_main_keys)
    return _MediaCandidates(
        main_paths=tuple(main_paths),
        main_keys=tuple(main_keys),
        thumb_keys=filtered_thumb_keys,
    )


def _message_datetime(value: Any) -> datetime | None:
    """Parse a stored create_time without letting one damaged row abort a read."""
    try:
        seconds = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    try:
        return datetime.fromtimestamp(seconds, WECHAT_TIME_ZONE)
    except (OSError, OverflowError, ValueError):
        return None


def _offline_media_refs(
    owner_id: str,
    kind: str,
    *,
    reason: str = OFFLINE_MEDIA_REASON,
) -> tuple[MediaRef, ...]:
    if kind not in MEDIA_KINDS and kind not in IMAGE_MEDIA_KINDS:
        return ()
    return (
        MediaRef(
            media_id=f"{owner_id}:m0",
            kind=kind,
            relative_path=None,
            role=MediaRole.main,
            quality=MediaQuality.unknown,
            status=MediaStatus.not_requested,
            reason=reason,
        ),
    )

class SqliteArchiveAdapter:
    """Offline, strictly read-only adapter over decrypted WeChat 4.x SQLite shards."""

    def __init__(
        self,
        library: Mapping[str, Any],
        *,
        source_id: str | None = None,
        scope_salt: str | None = None,
        media_root: Path | str | None = None,
        max_forward_depth: int = 6,
        max_forward_children: int = 5000,
        max_indexed_files: int = DEFAULT_MAX_INDEXED_FILES,
    ) -> None:
        if not isinstance(library, Mapping) or not library.get("root"):
            raise ValueError("library must be a dict containing a non-empty 'root' path")
        self._library = dict(library)
        self.max_forward_depth = min(6, max(1, int(max_forward_depth)))
        self.max_forward_children = min(5000, max(1, int(max_forward_children)))
        if isinstance(max_indexed_files, bool) or not isinstance(max_indexed_files, int) or max_indexed_files < 1:
            raise ValueError("max_indexed_files must be a positive integer")
        self.max_indexed_files = max_indexed_files
        self._explicit_scope_salt = scope_salt
        resolved_root = str(Path(self._library["root"]).resolve(strict=False))
        if source_id is not None:
            self.source_id = source_id
        else:
            root_digest = hashlib.sha256(resolved_root.encode("utf-8")).hexdigest()[:12]
            self.source_id = f"sqlite:{root_digest}"

        raw_wxid = str(self._library.get("wxid") or "").strip()
        if raw_wxid:
            acct_digest = hashlib.sha256(
                f"{self.source_id}:{raw_wxid}".encode("utf-8")
            ).hexdigest()[:12]
            self.account_scope = f"acct_{acct_digest}"
        else:
            self.account_scope = "acct_unknown"

        self._approved_root: Path | None = _resolve_approved_media_root(self._library, media_root)
        self._media_index: _MediaIndex | None = None
        self._inspected_media_cache: dict[str, _InspectedMedia] = {}
        self._archive: Archive | None = None

    @property
    def approved_root(self) -> Path | None:
        return self._approved_root

    def _get_media_index(self) -> _MediaIndex | None:
        if self._approved_root is None:
            return None
        if self._media_index is None:
            self._media_index = _MediaIndex(self._approved_root, max_files=self.max_indexed_files)
        return self._media_index

    def _compute_image_inspection(self, rel_posix: str) -> _InspectedMedia:
        if self._approved_root is None:
            return _InspectedMedia(
                relative_path=None,
                mime=None,
                content_hash=None,
                dimensions=None,
                frame_count=None,
                is_animated=None,
                status=MediaStatus.not_requested,
                reason=OFFLINE_MEDIA_REASON,
            )
        safe_path = resolve_safe_path(self._approved_root, rel_posix)
        if safe_path is None:
            return _InspectedMedia(
                relative_path=None,
                mime=None,
                content_hash=None,
                dimensions=None,
                frame_count=None,
                is_animated=None,
                status=MediaStatus.failed,
                reason="path_outside_root",
            )
        try:
            if not safe_path.is_file():
                return _InspectedMedia(
                    relative_path=None,
                    mime=None,
                    content_hash=None,
                    dimensions=None,
                    frame_count=None,
                    is_animated=None,
                    status=MediaStatus.missing,
                    reason=MEDIA_NOT_FOUND_REASON,
                )
            file_size = safe_path.stat().st_size
        except OSError:
            return _InspectedMedia(
                relative_path=rel_posix,
                mime=None,
                content_hash=None,
                dimensions=None,
                frame_count=None,
                is_animated=None,
                status=MediaStatus.failed,
                reason="read_error",
            )
        if file_size > MAX_MEDIA_FILE_BYTES:
            return _InspectedMedia(
                relative_path=rel_posix,
                mime=None,
                content_hash=None,
                dimensions=None,
                frame_count=None,
                is_animated=None,
                status=MediaStatus.failed,
                reason="file_too_large",
            )
        if safe_path.suffix.lower() not in IMAGE_EXTENSIONS:
            return _InspectedMedia(
                relative_path=rel_posix,
                mime=None,
                content_hash=None,
                dimensions=None,
                frame_count=None,
                is_animated=None,
                status=MediaStatus.failed,
                reason="unsupported_image_format",
            )
        try:
            content_hash = _sha256_file(safe_path)
        except OSError:
            return _InspectedMedia(
                relative_path=rel_posix,
                mime=None,
                content_hash=None,
                dimensions=None,
                frame_count=None,
                is_animated=None,
                status=MediaStatus.failed,
                reason="read_error",
            )
        try:
            with Image.open(safe_path, formats=tuple(sorted(SUPPORTED_IMAGE_FORMATS))) as img:
                image_format = str(img.format or "").upper()
                if image_format not in SUPPORTED_IMAGE_FORMATS:
                    return _InspectedMedia(
                        relative_path=rel_posix,
                        mime=None,
                        content_hash=content_hash,
                        dimensions=None,
                        frame_count=None,
                        is_animated=None,
                        status=MediaStatus.failed,
                        reason="unsupported_image_format",
                    )
                dimensions = img.size
                frame_count = 0
                pixels = 0
                for frame in range(MAX_IMAGE_FRAMES + 1):
                    try:
                        img.seek(frame)
                    except EOFError:
                        if not frame_count:
                            raise
                        break
                    pixels += img.width * img.height
                    if frame == MAX_IMAGE_FRAMES or pixels > MAX_IMAGE_TOTAL_PIXELS:
                        return _InspectedMedia(
                            relative_path=rel_posix,
                            mime=None,
                            content_hash=None,
                            dimensions=None,
                            frame_count=None,
                            is_animated=None,
                            status=MediaStatus.failed,
                            reason="too_many_frames" if frame == MAX_IMAGE_FRAMES else "too_many_pixels",
                        )
                    img.load()
                    frame_count += 1
                is_animated = frame_count > 1
                mime = img.get_format_mimetype()
        except Image.DecompressionBombError:
            return _InspectedMedia(
                relative_path=rel_posix,
                mime=None,
                content_hash=content_hash,
                dimensions=None,
                frame_count=None,
                is_animated=None,
                status=MediaStatus.failed,
                reason="too_many_pixels",
            )
        except (OSError, SyntaxError, ValueError, EOFError, MemoryError):
            return _InspectedMedia(
                relative_path=rel_posix,
                mime=None,
                content_hash=None,
                dimensions=None,
                frame_count=None,
                is_animated=None,
                status=MediaStatus.failed,
                reason="corrupt_image",
            )
        if not mime:
            mime = mimetypes.guess_type(safe_path.name)[0] or "application/octet-stream"
        return _InspectedMedia(
            relative_path=rel_posix,
            mime=mime,
            content_hash=content_hash,
            dimensions=dimensions,
            frame_count=frame_count,
            is_animated=is_animated,
            status=MediaStatus.readable,
            reason=None,
        )

    def _inspect_plain_entry(
        self,
        entry: _IndexedFile,
        *,
        media_id: str,
        kind: str,
        role: MediaRole,
        quality: MediaQuality,
    ) -> MediaRef:
        cached = self._inspected_media_cache.get(entry.rel_posix)
        if cached is None:
            cached = self._compute_image_inspection(entry.rel_posix)
            if len(self._inspected_media_cache) < _MAX_INSPECTED_CACHE:
                self._inspected_media_cache[entry.rel_posix] = cached
        return MediaRef(
            media_id=media_id,
            kind=kind,
            relative_path=cached.relative_path,
            mime=cached.mime,
            content_hash=cached.content_hash,
            dimensions=cached.dimensions,
            frame_count=cached.frame_count,
            is_animated=cached.is_animated,
            role=role,
            quality=quality,
            status=cached.status,
            reason=cached.reason,
        )

    def _resolve_media_refs(
        self,
        raw: dict[str, Any],
        *,
        owner_id: str,
        kind: str,
    ) -> tuple[MediaRef, ...]:
        if kind not in IMAGE_MEDIA_KINDS:
            if self._approved_root is None:
                return _offline_media_refs(owner_id, kind)
            return _offline_media_refs(owner_id, kind, reason=NON_IMAGE_MEDIA_REASON)

        if self._approved_root is None:
            return _offline_media_refs(owner_id, kind)

        index = self._get_media_index()
        if index is None:
            return _offline_media_refs(owner_id, kind)

        candidates = _extract_media_candidates(raw)
        if not candidates.has_any:
            return (
                MediaRef(
                    media_id=f"{owner_id}:m0",
                    kind=kind,
                    relative_path=None,
                    role=MediaRole.main,
                    quality=MediaQuality.unknown,
                    status=MediaStatus.not_requested,
                    reason=MEDIA_REF_UNAVAILABLE_REASON,
                ),
            )

        main_entry: _IndexedFile | None = None
        thumb_entry: _IndexedFile | None = None
        dat_matched = False

        def consider_plain(entry: _IndexedFile | None, *, force_thumb: bool = False) -> None:
            nonlocal main_entry, thumb_entry
            if entry is None:
                return
            if force_thumb or entry.is_thumb:
                if thumb_entry is None:
                    thumb_entry = entry
            elif main_entry is None:
                main_entry = entry

        for rel_candidate in candidates.main_paths:
            rel_lower = rel_candidate.lower()
            consider_plain(index.plain_by_rel.get(rel_lower))
            if rel_lower in index.dat_by_rel:
                dat_matched = True
            if main_entry is not None:
                break
            posix = PurePosixPath(rel_candidate)
            name_lower = posix.name.lower()
            for entry in index.plain_by_name.get(name_lower, ()):
                consider_plain(entry)
            if name_lower in index.dat_by_name:
                dat_matched = True
            if main_entry is not None:
                break
            stem_lower = posix.stem.lower()
            if stem_lower:
                for entry in index.plain_by_stem.get(stem_lower, ()):
                    consider_plain(entry)
                if stem_lower in index.dat_by_stem:
                    dat_matched = True
            if main_entry is not None:
                break

        if main_entry is None:
            for key in candidates.main_keys:
                for entry in index.plain_by_stem.get(key, ()):
                    consider_plain(entry)
                if key in index.dat_by_stem:
                    dat_matched = True
                if main_entry is not None:
                    break

        if main_entry is not None:
            return (
                self._inspect_plain_entry(
                    main_entry,
                    media_id=f"{owner_id}:m0",
                    kind=kind,
                    role=MediaRole.main,
                    quality=MediaQuality.original,
                ),
            )

        if thumb_entry is None:
            for tkey in candidates.thumb_keys:
                for entry in index.plain_by_stem.get(tkey, ()):
                    consider_plain(entry, force_thumb=True)
                if tkey in index.dat_by_stem:
                    dat_matched = True
                if thumb_entry is not None:
                    break

        if thumb_entry is not None:
            thumb_ref = self._inspect_plain_entry(
                thumb_entry,
                media_id=f"{owner_id}:m0",
                kind=kind,
                role=MediaRole.thumbnail,
                quality=MediaQuality.thumbnail,
            )
            if dat_matched:
                return (
                    thumb_ref,
                    MediaRef(
                        media_id=f"{owner_id}:main",
                        kind=kind,
                        relative_path=None,
                        role=MediaRole.main,
                        quality=MediaQuality.unknown,
                        status=MediaStatus.unsupported,
                        reason=ENCRYPTED_DAT_REASON,
                    ),
                )
            return (thumb_ref,)

        if dat_matched:
            return (
                MediaRef(
                    media_id=f"{owner_id}:m0",
                    kind=kind,
                    relative_path=None,
                    role=MediaRole.main,
                    quality=MediaQuality.unknown,
                    status=MediaStatus.unsupported,
                    reason=ENCRYPTED_DAT_REASON,
                ),
            )

        return (
            MediaRef(
                media_id=f"{owner_id}:m0",
                kind=kind,
                relative_path=None,
                role=MediaRole.main,
                quality=MediaQuality.unknown,
                status=MediaStatus.missing,
                reason=MEDIA_NOT_FOUND_REASON,
            ),
        )

    def _get_archive(self) -> Archive:
        if self._archive is None:
            self._archive = Archive(self._library)
        return self._archive

    def close(self) -> None:
        if self._archive is not None:
            self._archive.close()
            self._archive = None
        self._media_index = None
        self._inspected_media_cache.clear()

    def __enter__(self) -> SqliteArchiveAdapter:
        self._get_archive()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _pseudonymizer_for(self, group_id: str) -> Pseudonymizer:
        salt = (
            f"{self._explicit_scope_salt or ''}:{self.source_id}:{self.account_scope}:{group_id}"
        )
        return Pseudonymizer(salt)

    def list_groups(self) -> list[GroupInfo]:
        archive = self._get_archive()
        groups: list[GroupInfo] = []
        for row in archive.sessions():
            username = str(row.get("username") or "")
            if not row.get("is_group"):
                continue
            # Session ordering only needs sort_time; a per-group COUNT(*) is
            # expensive on large archives and the hint is not consumed by the UI.
            count_hint = None
            raw_ts = row.get("sort_time") or row.get("last_time")
            try:
                ts_int = int(raw_ts) if raw_ts is not None and not isinstance(raw_ts, bool) else 0
            except (TypeError, ValueError):
                ts_int = 0
            last_active_at = ts_int if ts_int > 0 else None
            groups.append(
                GroupInfo(
                    source_id=self.source_id,
                    account_scope=self.account_scope,
                    group_id=username,
                    display_name=str(row.get("display") or username),
                    message_count_hint=count_hint,
                    last_active_at=last_active_at,
                )
            )
        groups.sort(
            key=lambda info: (
                info.last_active_at is None,
                -(info.last_active_at or 0),
                info.group_id,
            )
        )
        return groups

    def list_group_members(
        self,
        group_id: str,
        time_range: TimeRange | None = None,
    ) -> list[dict[str, Any]]:
        """List local group members paired with deterministic pseudonyms."""
        archive = self._get_archive()
        if not any(row["username"] == group_id and row.get("is_group") for row in archive.sessions()):
            raise KeyError("group not found in SQLite archive")

        options = {"start": 1, "end": MAX_TIMESTAMP}
        if time_range is not None:
            if time_range.start is not None:
                options["start"] = max(options["start"], math.floor(time_range.start.timestamp()))
            if time_range.end is not None:
                options["end"] = min(options["end"], math.ceil(time_range.end.timestamp()))

        table = archive.data.msg_table_for(group_id)
        counts_by_wxid: dict[str, int] = {}
        last_by_wxid: dict[str, int] = {}

        if options["start"] <= options["end"]:
            for con in archive.data.msg_dbs:
                if table not in archive.data.tables_of(con):
                    continue
                with closing(con.execute(f'PRAGMA table_info("{table}")')) as schema:
                    cols = {row[1] for row in schema}
                if not {"real_sender_id", "create_time"} <= cols:
                    continue
                clauses, args = time_bounds(options["start"], options["end"])
                if "local_type" in cols:
                    clauses.append("(local_type IS NULL OR local_type NOT IN (10000, 10002))")
                where = " WHERE " + " AND ".join(clauses) if clauses else ""
                names = archive.data._name2id(con)
                query = (
                    f'SELECT real_sender_id, COUNT(*), MAX(create_time) '
                    f'FROM "{table}"{where} GROUP BY real_sender_id'
                )
                with closing(con.execute(query, args)) as cursor:
                    for sender_id, msg_count, max_ts in cursor:
                        wxid = str(names.get(sender_id) or "").strip()
                        if not wxid or wxid == "system":
                            continue
                        cnt = int(msg_count or 0)
                        if cnt > 0:
                            counts_by_wxid[wxid] = counts_by_wxid.get(wxid, 0) + cnt
                        try:
                            ts_int = (
                                int(max_ts)
                                if max_ts is not None and not isinstance(max_ts, bool)
                                else 0
                            )
                        except (TypeError, ValueError):
                            ts_int = 0
                        if ts_int > last_by_wxid.get(wxid, 0):
                            last_by_wxid[wxid] = ts_int

        all_wxids: list[str] = []
        seen_wxids: set[str] = set()
        for raw_wxid in (*counts_by_wxid.keys(), *(archive.data.room_members.get(group_id, ()) or ())):
            wxid = str(raw_wxid or "").strip()
            if not wxid or wxid == "system" or wxid in seen_wxids:
                continue
            seen_wxids.add(wxid)
            all_wxids.append(wxid)

        pseudonymizer = self._pseudonymizer_for(group_id)
        by_pseudonym: dict[str, dict[str, Any]] = {}
        for wxid in all_wxids:
            display_name = str(archive.data.name_of(wxid) or wxid).strip() or wxid
            pseudonym = pseudonymizer.pseudonymize(wxid, display_name=display_name)
            cnt = counts_by_wxid.get(wxid, 0)
            last_ts = last_by_wxid.get(wxid, 0)
            existing = by_pseudonym.get(pseudonym)
            if existing is None:
                by_pseudonym[pseudonym] = {
                    "sender_pseudonym": pseudonym,
                    "display_name": display_name,
                    "message_count": cnt,
                    "last_active_at": last_ts if last_ts > 0 else None,
                }
            else:
                existing["message_count"] += cnt
                prev_ts = existing["last_active_at"] or 0
                if last_ts > prev_ts:
                    existing["last_active_at"] = last_ts

        members = list(by_pseudonym.values())
        members.sort(
            key=lambda item: (
                -item["message_count"],
                -(item["last_active_at"] or 0),
                item["display_name"].casefold(),
                item["sender_pseudonym"],
            )
        )
        return members

    def _convert_forward_record(
        self,
        record: Any,
        *,
        parent_id: str,
        parent_sent_at: datetime,
        pseudonymizer: Pseudonymizer,
        scope: tuple[str, str, str],
        depth: int,
        budget: list[int],
    ) -> tuple[tuple[ForwardChild, ...], bool]:
        if not isinstance(record, dict):
            return (), False
        raw_children = record.get("messages")
        truncated = bool(record.get("truncated", False) or record.get("notice"))
        if not isinstance(raw_children, list) or not raw_children:
            return (), truncated

        if depth >= self.max_forward_depth:
            return (), True

        children: list[ForwardChild] = []
        for idx, item in enumerate(raw_children):
            if budget[0] <= 0:
                truncated = True
                break
            if not isinstance(item, dict):
                continue
            budget[0] -= 1

            fwd_hash = str(item.get("_forward_id") or "").strip()
            child_id = f"{parent_id}/f{idx}:{fwd_hash[:8]}" if fwd_hash else f"{parent_id}/f{idx}"
            child_kind = str(item.get("kind") or "other").strip() or "other"
            try:
                ts = int(item.get("create_time") or 0)
                child_sent_at = (
                    datetime.fromtimestamp(ts, WECHAT_TIME_ZONE) if ts > 0 else parent_sent_at
                )
            except (TypeError, ValueError, OSError, OverflowError):
                child_sent_at = parent_sent_at

            child_sender = pseudonymizer.pseudonymize(
                item.get("sender_wxid"),
                display_name=item.get("sender"),
                is_system=(child_kind == "system"),
            )
            child_extra = item.get("extra") if isinstance(item.get("extra"), dict) else {}
            nested_children, nested_truncated = self._convert_forward_record(
                item.get("forward"),
                parent_id=child_id,
                parent_sent_at=child_sent_at,
                pseudonymizer=pseudonymizer,
                scope=scope,
                depth=depth + 1,
                budget=budget,
            )
            children.append(
                ForwardChild(
                    child_id=child_id,
                    sender_pseudonym=child_sender,
                    sent_at=child_sent_at,
                    kind=child_kind,
                    text=str(item.get("text") or ""),
                    media_refs=self._resolve_media_refs(item, owner_id=child_id, kind=child_kind),
                    link_meta=link_meta(child_kind, child_extra),
                    forward_children=nested_children,
                    reply_to=quote_ref(item, pseudonymizer, scope),
                    truncated=nested_truncated,
                )
            )
            truncated = truncated or nested_truncated
        return tuple(children), truncated

    def _normalize_message(
        self,
        archive: Archive,
        raw: dict[str, Any],
        *,
        group_id: str,
        sent_at: datetime,
        pseudonymizer: Pseudonymizer,
    ) -> Message:
        kind = str(raw.get("kind") or "other").strip() or "other"

        sender_pseudonym = pseudonymizer.pseudonymize(
            raw.get("sender_wxid"),
            display_name=raw.get("sender"),
            is_system=(kind == "system"),
        )
        raw_server_id = str(raw.get("server_id") or "").strip()
        raw_shard = raw.get("shard")
        shard = int(raw_shard) if isinstance(raw_shard, int) and not isinstance(raw_shard, bool) else None
        raw_local_id = raw.get("local_id")
        local_id = (
            int(raw_local_id)
            if isinstance(raw_local_id, int) and not isinstance(raw_local_id, bool)
            else None
        )
        text = str(raw.get("text") or "")
        scope = (self.source_id, self.account_scope, group_id)

        message_id = make_stable_message_id(
            server_id=raw_server_id,
            scope=scope,
            shard=shard,
            local_id=local_id,
            sent_at=sent_at,
            fallback_payload={
                "group_id": group_id,
                "sender_pseudonym": sender_pseudonym,
                "sent_at": sent_at.astimezone(timezone.utc).isoformat(),
                "kind": kind,
                "text": text,
            },
        )
        extra = raw.get("extra") if isinstance(raw.get("extra"), dict) else {}
        media_refs = self._resolve_media_refs(raw, owner_id=message_id, kind=kind)
        link = link_meta(kind, extra)
        reply_to = quote_ref(raw, pseudonymizer, scope)

        forward_children: tuple[ForwardChild, ...] = ()
        forward_truncated = False
        if kind == "chatrecord":
            record = build_forward(
                archive.data,
                raw,
                limit=self.max_forward_children,
            )
            forward_children, forward_truncated = self._convert_forward_record(
                record,
                parent_id=message_id,
                parent_sent_at=sent_at,
                pseudonymizer=pseudonymizer,
                scope=scope,
                depth=0,
                budget=[self.max_forward_children],
            )

        locator = LocalEvidenceLocator(
            source_type="sqlite",
            source_ref=self.source_id,
            shard=shard,
            local_id=local_id,
            server_id=raw_server_id or None,
        )
        return Message(
            source_id=self.source_id,
            account_scope=self.account_scope,
            group_id=group_id,
            message_id=message_id,
            sender_pseudonym=sender_pseudonym,
            sent_at=sent_at,
            kind=kind,
            text=text,
            media_refs=media_refs,
            link_meta=link,
            forward_children=forward_children,
            forward_truncated=forward_truncated,
            reply_to=reply_to,
            local_evidence=locator,
        )

    def _iter_messages(
        self,
        group_id: str,
        time_range: TimeRange | None = None,
        *,
        on_diagnostic: Callable[[str], None] | None = None,
    ) -> Iterator[Message]:
        archive = self._get_archive()
        if not any(row["username"] == group_id and row.get("is_group") for row in archive.sessions()):
            raise KeyError("group not found in SQLite archive")

        # Bound the SQL input before heapq merges shards. SQLite can store text
        # in an integer column and Python cannot compare it with a timestamp.
        valid_bounds = {"start": 1, "end": MAX_TIMESTAMP}
        options = dict(valid_bounds)
        if time_range is not None:
            if time_range.start is not None:
                options["start"] = max(options["start"], math.floor(time_range.start.timestamp()))
            if time_range.end is not None:
                # core.data.time_bounds uses closed [start, end]; query coarsely
                # and strictly enforce half-open [start, end) below.
                options["end"] = min(options["end"], math.ceil(time_range.end.timestamp()))

        pseudonymizer = self._pseudonymizer_for(group_id)
        invalid_timestamps = 0
        if on_diagnostic is not None:
            invalid_timestamps = archive.message_count(group_id, {}) - archive.message_count(group_id, valid_bounds)
        for raw in archive.messages(group_id, options=options, descending=False):
            sent_at = _message_datetime(raw.get("create_time"))
            if sent_at is None:
                invalid_timestamps += 1
                continue
            if time_range is not None and not time_range.contains(sent_at):
                continue
            yield self._normalize_message(
                archive,
                raw,
                group_id=group_id,
                sent_at=sent_at,
                pseudonymizer=pseudonymizer,
            )
        if invalid_timestamps and on_diagnostic is not None:
            on_diagnostic(f"sqlite_invalid_timestamp_rows:{invalid_timestamps}")

    def iter_messages(
        self,
        group_id: str,
        time_range: TimeRange | None = None,
    ) -> Iterator[Message]:
        return self._iter_messages(group_id, time_range=time_range)

    def build_snapshot(
        self,
        group_id: str,
        time_range: TimeRange | None = None,
    ) -> Snapshot:
        builder = SnapshotBuilder(
            source_id=self.source_id,
            account_scope=self.account_scope,
            group_id=group_id,
            time_range=time_range,
            timezone_name=TIMEZONE_NAME,
        )
        builder.add_diagnostic("sqlite_offline_read_only_mode")
        builder.add_messages(
            self._iter_messages(
                group_id,
                time_range=time_range,
                on_diagnostic=builder.add_diagnostic,
            )
        )
        if self._media_index is not None and self._media_index.truncated:
            builder.add_diagnostic(f"sqlite_media_index_truncated:{self.max_indexed_files}")
        return builder.build()

    def page_messages(
        self,
        group_id: str,
        time_range: TimeRange | None = None,
        *,
        limit: int = 100,
        after: MessageCursor | None = None,
    ) -> MessagePage:
        return self.build_snapshot(group_id, time_range=time_range).page_messages(
            limit=limit,
            after=after,
        )
