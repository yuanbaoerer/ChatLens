"""Versioned, content-addressed cache keys for deterministic analyzer stages.

Snapshot IDs are content digests produced by ``SnapshotBuilder``: the same
message set, coverage and diagnostics yields the same ID, while inserted,
edited or deleted messages yield a new ID. Cacheable analyzers must not depend
on the wall clock, run ID, workspace paths or provider output. Provider/model/
prompt identifiers and prerequisite outputs are part of the key so a version or
upstream-stage change invalidates downstream cache entries.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from analytics.analyzer import AnalysisContext, Analyzer
from analytics.models import Snapshot

CACHE_KEY_VERSION = "cl-17-v1"


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _jsonable(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _canonical(value: Any) -> str:
    return json.dumps(
        _jsonable(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def snapshot_fingerprint(snapshot: Snapshot) -> str:
    """Return the content-addressed snapshot ID used for cache invalidation."""
    if not isinstance(snapshot, Snapshot):
        raise TypeError("snapshot must be a Snapshot")
    if not isinstance(snapshot.snapshot_id, str) or not snapshot.snapshot_id:
        raise ValueError("snapshot_id must be a non-empty string")
    return snapshot.snapshot_id


def prerequisite_digest(analyzer: Analyzer, context: AnalysisContext) -> str:
    """Digest prerequisite stage outputs so upstream changes invalidate this key."""
    if not isinstance(analyzer, Analyzer):
        raise TypeError("analyzer must be an Analyzer")
    if not isinstance(context, AnalysisContext):
        raise TypeError("context must be an AnalysisContext")
    payload: dict[str, Any] = {}
    for analyzer_id in sorted(set(analyzer.prerequisites)):
        payload[analyzer_id] = _jsonable(context.stage_outputs.get(analyzer_id))
    return _digest(payload)


def analyzer_cache_key(
    analyzer: Analyzer,
    context: AnalysisContext,
    snapshot: Snapshot,
) -> str:
    """Return a stable key for one deterministic stage result."""
    if not isinstance(analyzer, Analyzer):
        raise TypeError("analyzer must be an Analyzer")
    if not isinstance(context, AnalysisContext):
        raise TypeError("context must be an AnalysisContext")
    if not getattr(analyzer, "cacheable", False):
        raise ValueError(f"analyzer {analyzer.analyzer_id!r} is not cacheable")
    payload = {
        "cache_key_version": CACHE_KEY_VERSION,
        "analyzer_id": analyzer.analyzer_id,
        "analyzer_version": analyzer.version,
        "config_version": context.config_version,
        "config": _jsonable(context.config),
        "snapshot_fingerprint": snapshot_fingerprint(snapshot),
        "model_id": context.model_id,
        "prompt_version": context.prompt_version,
        "provider": context.provider,
        "prompt_hash": context.prompt_hash,
        "prerequisite_digest": prerequisite_digest(analyzer, context),
    }
    return _digest(payload)
