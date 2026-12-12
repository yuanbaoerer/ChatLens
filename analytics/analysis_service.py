"""Single-worker analysis service with bounded queue, progress and cancellation."""
from __future__ import annotations

import copy
import json
import logging
import os
import queue
import shutil
import threading
import uuid
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from analytics.analyzer import (
    AnalysisCancelled,
    AnalysisContext,
    AnalysisResult,
    Analyzer,
    AnalyzerRegistry,
    AnalyzerRegistryError,
    Cancellation,
    ProgressReporter,
)
from analytics.analysis_store import (
    RunManifest,
    RunRecord,
    RunStatus,
    RunStore,
    StageSpec,
    StageStatus,
)
from analytics.cache import (
    analyzer_cache_key,
    prerequisite_digest,
    snapshot_fingerprint,
)
from analytics.models import Snapshot
from analytics.privacy import ensure_private_directory
from analytics.retention import RetentionPolicy, RetentionPurgeResult

LOG = logging.getLogger(__name__)


class AnalysisQueueFull(RuntimeError):
    """Raised when the bounded analysis queue has no admission slot."""


class AnalysisServiceClosed(RuntimeError):
    """Raised when submitting to a closed analysis service."""


class AnalysisWorkspaceBusy(RuntimeError):
    """Raised when another analysis service already owns the workspace."""


_MAX_PROGRESS_MESSAGE = 500


def _acquire_workspace_lock(workspace: Path) -> int:
    lock_path = workspace / ".analysis-service.lock"
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        os.close(fd)
        raise AnalysisWorkspaceBusy(
            f"analysis workspace is already in use: {workspace}"
        ) from error
    return fd


def _release_workspace_lock(fd: int) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        os.close(fd)


class AnalysisResultError(ValueError):
    """Raised when an analyzer result cannot be validated or persisted."""


@dataclass(frozen=True)
class _Request:
    run_id: str
    snapshot: Snapshot
    context: AnalysisContext
    plan: tuple[Analyzer, ...]
    stages: tuple[StageSpec, ...]
    cancellation: Cancellation


class _BoundedJobQueue:
    """Bounded FIFO that can drop a cancelled run without waiting for the worker."""

    def __init__(self, capacity: int) -> None:
        self._capacity = capacity
        self._items: deque[_Request] = deque()
        self._condition = threading.Condition()

    def put_nowait(self, request: _Request) -> None:
        with self._condition:
            if len(self._items) >= self._capacity:
                raise queue.Full
            self._items.append(request)
            self._condition.notify()

    def get(self, timeout: float | None = None) -> _Request:
        with self._condition:
            if not self._items:
                if not self._condition.wait(timeout):
                    raise queue.Empty
            if not self._items:
                raise queue.Empty
            return self._items.popleft()

    def full(self) -> bool:
        with self._condition:
            return len(self._items) >= self._capacity

    def remove(self, run_id: str) -> bool:
        with self._condition:
            for index, request in enumerate(self._items):
                if request.run_id == run_id:
                    del self._items[index]
                    self._condition.notify_all()
                    return True
            return False

    def drain(self) -> tuple[_Request, ...]:
        with self._condition:
            items = tuple(self._items)
            self._items.clear()
            self._condition.notify_all()
            return items


def _snapshot_evidence_ids(snapshot: Snapshot) -> set[str]:
    evidence: set[str] = set()

    def add_child(child) -> None:
        evidence.add(child.child_id)
        for nested in child.forward_children:
            add_child(nested)

    for message in snapshot.messages:
        evidence.add(message.message_id)
        for child in message.forward_children:
            add_child(child)
    return evidence


class AnalysisService:
    """One background worker, one bounded queue, transactional run lifecycle.

    Queued and running runs can be cancelled. A stage failure skips its
    dependents while independent stages continue. Startup recovery changes only
    leftover queued/running records to ``interrupted``.
    """

    def __init__(
        self,
        registry: AnalyzerRegistry,
        workspace: Path | str,
        *,
        queue_capacity: int = 8,
        store: RunStore | None = None,
        clock: Callable[[], datetime] | None = None,
        cache_enabled: bool = True,
        max_cache_entries: int = 500,
        max_cache_bytes: int | None = 64 * 1024 * 1024,
        retention_policy: RetentionPolicy | None = None,
    ) -> None:
        if not isinstance(registry, AnalyzerRegistry):
            raise TypeError("registry must be an AnalyzerRegistry")
        if isinstance(queue_capacity, bool) or not isinstance(queue_capacity, int) or queue_capacity < 1:
            raise ValueError("queue_capacity must be a positive integer")
        if not isinstance(cache_enabled, bool):
            raise TypeError("cache_enabled must be a boolean")
        if (
            isinstance(max_cache_entries, bool)
            or not isinstance(max_cache_entries, int)
            or not 1 <= max_cache_entries <= 100_000
        ):
            raise ValueError("max_cache_entries must be an integer between 1 and 100000")
        if max_cache_bytes is not None and (
            isinstance(max_cache_bytes, bool)
            or not isinstance(max_cache_bytes, int)
            or max_cache_bytes < 1
        ):
            raise ValueError("max_cache_bytes must be a positive integer or None")
        if retention_policy is not None and not isinstance(retention_policy, RetentionPolicy):
            raise TypeError("retention_policy must be a RetentionPolicy or None")
        self.workspace = Path(workspace).resolve()
        if self.workspace.exists() and not self.workspace.is_dir():
            raise ValueError("analysis workspace must be a directory")
        ensure_private_directory(self.workspace)
        self._lock_guard = threading.Lock()
        self._lock_fd: int | None = None
        self._lock_fd = _acquire_workspace_lock(self.workspace)
        try:
            if store is None:
                store = RunStore(self.workspace)
            elif not isinstance(store, RunStore):
                raise TypeError("store must be a RunStore")
            elif store.workspace != self.workspace:
                raise ValueError("store workspace does not match service workspace")

            self.registry = registry
            self.store = store
            self.queue_capacity = queue_capacity
            self.cache_enabled = cache_enabled
            self.max_cache_entries = max_cache_entries
            self.max_cache_bytes = max_cache_bytes
            self.retention_policy = retention_policy
            self._clock = clock or (lambda: datetime.now(timezone.utc))

            self._queue = _BoundedJobQueue(queue_capacity)
            self._admission_lock = threading.Lock()
            self._state_lock = threading.RLock()
            self._stop = threading.Event()
            self._closed = False
            self._events: dict[str, threading.Event] = {}
            self._tokens: dict[str, Cancellation] = {}

            self.recovered_runs = self.store.recover_interrupted(now=self._now())
            self._cleanup_empty_run_dirs()
            self._cleanup_orphan_run_dirs()
            self._worker = threading.Thread(
                target=self._worker_loop,
                name="chatlens-analysis",
                daemon=True,
            )
            self._worker.start()
            self._apply_retention()
        except BaseException:
            self._release_lock()
            raise

    def _now(self) -> datetime:
        value = self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("analysis clock must return a timezone-aware datetime")
        return value.astimezone(timezone.utc)

    def submit(
        self,
        snapshot: Snapshot,
        context: AnalysisContext | None = None,
        *,
        extra_analyzers: Iterable[Analyzer] = (),
        override_analyzers: Iterable[Analyzer] = (),
    ) -> str:
        """Persist a queued run and enqueue it; returns the new run ID."""
        if not isinstance(snapshot, Snapshot):
            raise TypeError("snapshot must be a Snapshot")
        if context is not None and not isinstance(context, AnalysisContext):
            raise TypeError("context must be an AnalysisContext or None")
        extras = tuple(extra_analyzers)
        overrides = tuple(override_analyzers)
        if extras or overrides:
            base_analyzers = list(self.registry.analyzers)
            if overrides:
                base_ids = {analyzer.analyzer_id for analyzer in base_analyzers}
                extra_ids = {getattr(analyzer, "analyzer_id", None) for analyzer in extras}
                override_map: dict[str, Analyzer] = {}
                for analyzer in overrides:
                    if not isinstance(analyzer, Analyzer):
                        raise TypeError("override_analyzers entries must be Analyzer instances")
                    analyzer_id = getattr(analyzer, "analyzer_id", None)
                    if (
                        not isinstance(analyzer_id, str)
                        or not analyzer_id
                        or analyzer_id != analyzer_id.strip()
                    ):
                        raise AnalyzerRegistryError(
                            "invalid_analyzer_id",
                            "analyzer_id must be a non-empty string without surrounding whitespace",
                            analyzer_ids=(str(analyzer_id or ""),),
                        )
                    if analyzer_id not in base_ids:
                        raise AnalyzerRegistryError(
                            "unknown_override_analyzer",
                            f"override analyzer_id is not registered: {analyzer_id}",
                            analyzer_ids=(analyzer_id,),
                        )
                    if analyzer_id in override_map:
                        raise AnalyzerRegistryError(
                            "duplicate_analyzer_id",
                            f"duplicate override analyzer_id: {analyzer_id}",
                            analyzer_ids=(analyzer_id,),
                        )
                    if analyzer_id in extra_ids:
                        raise AnalyzerRegistryError(
                            "duplicate_analyzer_id",
                            f"override analyzer_id conflicts with extra_analyzers: {analyzer_id}",
                            analyzer_ids=(analyzer_id,),
                        )
                    override_map[analyzer_id] = analyzer
                base_analyzers = [
                    override_map.get(analyzer.analyzer_id, analyzer)
                    for analyzer in base_analyzers
                ]
            plan = AnalyzerRegistry(tuple(base_analyzers) + extras).plan()
        else:
            plan = self.registry.plan()
        now = self._now()
        run_id = uuid.uuid4().hex
        stages = tuple(
            StageSpec(
                index=index,
                analyzer_id=str(getattr(analyzer, "analyzer_id")),
                version=str(getattr(analyzer, "version")),
                prerequisites=tuple(getattr(analyzer, "prerequisites", ())),
                supported_message_types=frozenset(getattr(analyzer, "supported_message_types", frozenset())),
                estimated_workload=int(getattr(analyzer, "estimated_workload", 0)),
            )
            for index, analyzer in enumerate(plan)
        )
        event = threading.Event()
        supplied_context = context or AnalysisContext()
        run_dir = self.run_workspace(run_id)
        context = replace(
            supplied_context,
            run_id=run_id,
            workspace=run_dir,
            config=copy.deepcopy(dict(supplied_context.config)),
        )
        manifest = RunManifest(
            run_id=run_id,
            snapshot_id=snapshot.snapshot_id,
            source_id=snapshot.source_id,
            account_scope=snapshot.account_scope,
            group_id=snapshot.group_id,
            time_range=snapshot.time_range,
            timezone=snapshot.timezone,
            coverage=snapshot.coverage.to_dict(),
            config_version=context.config_version,
            model_id=context.model_id,
            prompt_version=context.prompt_version,
            provider=context.provider,
            prompt_hash=context.prompt_hash,
            created_at=now,
            stages=stages,
            diagnostics=tuple(snapshot.diagnostics),
        )
        request = _Request(
            run_id=run_id,
            snapshot=snapshot,
            context=context,
            plan=plan,
            stages=stages,
            cancellation=Cancellation(),
        )

        with self._admission_lock:
            if self._closed:
                raise AnalysisServiceClosed("analysis service is closed")
            if self._queue.full():
                raise AnalysisQueueFull(f"analysis queue is full (capacity={self.queue_capacity})")

            with self._state_lock:
                if self._closed:
                    raise AnalysisServiceClosed("analysis service is closed")
                ensure_private_directory(run_dir, exist_ok=False)
                try:
                    self.store.create_run(manifest)
                except BaseException:
                    self._discard_empty_run_dir(run_id)
                    raise
                self._events[run_id] = event
                self._tokens[run_id] = request.cancellation
                try:
                    self._queue.put_nowait(request)
                except queue.Full as error:
                    self._events.pop(run_id, None)
                    self._tokens.pop(run_id, None)
                    self.store.cancel_run(run_id, now=self._now())
                    self._discard_empty_run_dir(run_id)
                    raise AnalysisQueueFull(
                        f"analysis queue is full (capacity={self.queue_capacity})"
                    ) from error
        return run_id

    def get(self, run_id: str) -> RunRecord | None:
        """Return the current run record, or None when the run is unknown."""
        return self.store.get_run(run_id)

    def list_runs(self, limit: int = 50) -> tuple[RunRecord, ...]:
        """Return recent run records, newest first."""
        return self.store.list_runs(limit)

    def cache_stats(self) -> dict[str, int]:
        """Return current deterministic stage cache counts and total payload bytes."""
        return self.store.cache_stats()

    def clear_cache(self) -> dict[str, Any]:
        """Clear all deterministic stage cache entries and return updated stats."""
        with self._state_lock:
            cleared = self.store.clear_stage_cache()
            stats = self.store.cache_stats()
        return {"cleared_entries": cleared, **stats}

    def delete_run(self, run_id: str) -> bool:
        """Delete a finished/cancelled/interrupted run and its workspace artifacts."""
        run_dir = self.run_workspace(run_id)
        runs_root = (self.workspace / "runs").resolve()
        with self._state_lock:
            deleted = self.store.delete_run(run_id)
            if not deleted:
                return False
            self._events.pop(run_id, None)
            self._tokens.pop(run_id, None)
            resolved_dir = run_dir.resolve()
            if resolved_dir != runs_root and resolved_dir.is_relative_to(runs_root) and resolved_dir.exists():
                try:
                    shutil.rmtree(resolved_dir)
                except OSError as error:
                    LOG.warning(
                        "analysis run workspace cleanup failed run_id=%s error=%s",
                        run_id,
                        type(error).__name__,
                    )
            return True

    def set_retention_policy(self, policy: RetentionPolicy | None) -> None:
        if policy is not None and not isinstance(policy, RetentionPolicy):
            raise TypeError("policy must be a RetentionPolicy or None")
        self.retention_policy = policy

    def retention_status(self) -> dict[str, Any]:
        refs = self.store.list_run_refs()
        active = sum(1 for _run_id, _created_at, status in refs if not status.is_terminal)
        return {
            "policy": self.retention_policy.to_dict() if self.retention_policy else None,
            "runs": len(refs),
            "active_runs": active,
        }

    def purge_retention(
        self,
        policy: RetentionPolicy | None = None,
        *,
        now: datetime | None = None,
    ) -> RetentionPurgeResult:
        """Delete terminal runs beyond an age/count policy; active runs are kept."""
        selected = self.retention_policy if policy is None else policy
        if selected is None:
            return RetentionPurgeResult((), 0, 0, 0, 0)
        if not isinstance(selected, RetentionPolicy):
            raise TypeError("policy must be a RetentionPolicy or None")
        moment = now or self._now()
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        cutoff = (
            moment - timedelta(days=selected.max_age_days)
            if selected.max_age_days is not None
            else None
        )
        deleted: list[str] = []
        kept = skipped_active = skipped_invalid = failed = 0
        for index, (run_id, created_at, status) in enumerate(self.store.list_run_refs()):
            if not status.is_terminal:
                skipped_active += 1
                continue
            try:
                created = datetime.fromisoformat(created_at)
            except (TypeError, ValueError):
                skipped_invalid += 1
                continue
            if created.tzinfo is None or created.utcoffset() is None:
                skipped_invalid += 1
                continue
            age_expired = cutoff is not None and created < cutoff
            count_expired = selected.max_runs is not None and index >= selected.max_runs
            if not age_expired and not count_expired:
                kept += 1
                continue
            try:
                if self.delete_run(run_id):
                    deleted.append(run_id)
                else:
                    failed += 1
            except ValueError:
                skipped_active += 1
            except OSError:
                failed += 1
        self._cleanup_orphan_run_dirs()
        return RetentionPurgeResult(
            tuple(deleted),
            kept,
            skipped_active,
            skipped_invalid,
            failed,
        )

    def _apply_retention(self) -> None:
        if self.retention_policy is None:
            return
        try:
            self.purge_retention()
        except Exception as error:
            LOG.warning(
                "analysis retention purge failed error=%s",
                type(error).__name__,
            )

    def run_workspace(self, run_id: str) -> Path:
        """Return the per-run directory used for artifacts and analyzer files."""
        if (
            not isinstance(run_id, str)
            or not run_id
            or run_id in (".", "..")
            or "/" in run_id
            or "\\" in run_id
        ):
            raise ValueError("run_id must be a non-empty path component")
        return self.workspace / "runs" / run_id

    def _discard_empty_run_dir(self, run_id: str) -> None:
        try:
            self.run_workspace(run_id).rmdir()
        except OSError:
            pass

    def _cleanup_empty_run_dirs(self) -> None:
        runs = self.workspace / "runs"
        if not runs.is_dir():
            return
        for path in runs.iterdir():
            if path.is_dir():
                try:
                    path.rmdir()
                except OSError:
                    pass

    def _cleanup_orphan_run_dirs(self) -> int:
        runs_root = (self.workspace / "runs").resolve()
        if not runs_root.is_dir():
            return 0
        removed = 0
        with self._state_lock:
            refs = self.store.list_run_refs()
            known_run_ids = {run_id for run_id, _created_at, _status in refs}
            exhaustive = len(refs) < 100_000
            for entry in runs_root.iterdir():
                if entry.is_symlink() or not entry.is_dir():
                    continue
                run_id = entry.name
                if run_id in known_run_ids:
                    continue
                if not exhaustive and self.store.get_run(run_id) is not None:
                    continue
                resolved = entry.resolve()
                if resolved == runs_root or not resolved.is_relative_to(runs_root):
                    continue
                try:
                    shutil.rmtree(resolved)
                    removed += 1
                except OSError as error:
                    LOG.warning(
                        "analysis orphan workspace cleanup failed run_id=%s error=%s",
                        run_id,
                        type(error).__name__,
                    )
        return removed

    def _release_lock(self) -> None:
        with self._lock_guard:
            fd = self._lock_fd
            self._lock_fd = None
        if fd is not None:
            _release_workspace_lock(fd)

    def wait(self, run_id: str, timeout: float | None = None) -> RunRecord:
        """Wait for a terminal run state and return its record."""
        if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (int, float))):
            raise TypeError("timeout must be a number or None")
        if timeout is not None and timeout < 0:
            raise ValueError("timeout must not be negative")
        event = self._events.get(run_id)
        if event is None:
            record = self.store.get_run(run_id)
            if record is None:
                raise KeyError(run_id)
            if record.status.is_terminal:
                return record
            raise RuntimeError(f"analysis run {run_id} has no completion event")
        completed = event.wait(timeout)
        record = self.store.get_run(run_id)
        if record is None:
            raise KeyError(run_id)
        if not completed and not record.status.is_terminal:
            raise TimeoutError(f"analysis run {run_id} is still {record.status.value}")
        return record

    def cancel(self, run_id: str) -> bool:
        """Cancel a queued or running run; returns whether cancellation took effect."""
        with self._state_lock:
            record = self.store.get_run(run_id)
            if record is None:
                raise KeyError(run_id)
            if record.status not in (RunStatus.queued, RunStatus.running):
                return False
            changed = self.store.cancel_run(run_id, now=self._now())
            if changed:
                if record.status is RunStatus.queued:
                    self._queue.remove(run_id)
                    self._discard_empty_run_dir(run_id)
                token = self._tokens.pop(run_id, None)
                event = self._events.pop(run_id, None)
                if token is not None:
                    token.cancel()
                if event is not None:
                    event.set()
            return changed

    def close(self, *, wait: bool = True, timeout: float = 5.0) -> None:
        with self._state_lock:
            self._closed = True
            self._stop.set()
            for request in self._queue.drain():
                self._discard_empty_run_dir(request.run_id)
            try:
                self.store.recover_interrupted(now=self._now())
            except Exception as error:
                LOG.error("analysis shutdown recovery failed error=%s", type(error).__name__)
            for event in self._events.values():
                event.set()
            self._events.clear()
            for token in self._tokens.values():
                token.cancel()
            self._tokens.clear()
        if wait and self._worker is not threading.current_thread():
            self._worker.join(timeout=timeout)
        if not self._worker.is_alive():
            self._release_lock()

    def __enter__(self) -> "AnalysisService":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    def _worker_loop(self) -> None:
        try:
            while not self._stop.is_set():
                try:
                    request = self._queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                if self._stop.is_set():
                    break
                try:
                    self._execute(request)
                except Exception as error:  # pragma: no cover - defensive boundary
                    LOG.error(
                        "analysis worker failed run_id=%s error=%s",
                        request.run_id,
                        type(error).__name__,
                    )
                    self._abort_run(request.run_id)
        finally:
            if self._closed:
                with self._state_lock:
                    if self._closed:
                        self._release_lock()

    def _abort_run(self, run_id: str) -> None:
        with self._state_lock:
            try:
                record = self.store.get_run(run_id)
                if record is not None and record.status is RunStatus.running:
                    for stage in record.stages:
                        if stage.status is StageStatus.running:
                            self.store.complete_stage_failure(
                                run_id,
                                stage.analyzer_id,
                                error_type="internal_error",
                                diagnostics=("internal_error",),
                                finished_at=self._now(),
                            )
                        elif stage.status is StageStatus.pending:
                            self.store.mark_stage_skipped(
                                run_id,
                                stage.analyzer_id,
                                diagnostics=("internal_error",),
                                finished_at=self._now(),
                            )
                    self.store.finish_run(
                        run_id,
                        RunStatus.failed,
                        diagnostics=("internal_error",),
                        artifacts=(),
                        finished_at=self._now(),
                    )
            except Exception:
                pass
            self._signal(run_id)

    def _execute(self, request: _Request) -> None:
        with self._state_lock:
            if not self.store.mark_running(request.run_id, self._now()):
                self._signal(request.run_id)
                return
        LOG.info(
            "analysis run started run_id=%s stages=%d",
            request.run_id,
            len(request.plan),
        )

        succeeded: set[str] = set()
        failed: set[str] = set()
        skipped: set[str] = set()
        completed_outputs: dict[str, Mapping[str, object]] = {}

        for stage, analyzer in zip(request.stages, request.plan):
            if request.cancellation.is_cancelled:
                self._signal(request.run_id)
                return
            with self._state_lock:
                current = self.store.get_run(request.run_id)
                if current is None or current.status is not RunStatus.running:
                    self._signal(request.run_id)
                    return
            missing = [dependency for dependency in stage.prerequisites if dependency not in succeeded]
            if missing:
                with self._state_lock:
                    self.store.mark_stage_skipped(
                        request.run_id,
                        stage.analyzer_id,
                        diagnostics=(f"dependency_failed:{','.join(sorted(missing))}",),
                        finished_at=self._now(),
                    )
                skipped.add(stage.analyzer_id)
                continue
            with self._state_lock:
                if not self.store.start_stage(request.run_id, stage.analyzer_id, self._now()):
                    self._signal(request.run_id)
                    return

            progress = ProgressReporter(
                self._progress_callback(request.run_id, stage.analyzer_id)
            )
            stage_context = replace(request.context, stage_outputs=dict(completed_outputs))
            cache_key: str | None = None
            cache_prerequisite_digest: str | None = None
            cache_hit = False
            result: AnalysisResult | None = None
            if self.cache_enabled and getattr(analyzer, "cacheable", False):
                try:
                    cache_prerequisite_digest = prerequisite_digest(analyzer, stage_context)
                    cache_key = analyzer_cache_key(
                        analyzer,
                        stage_context,
                        request.snapshot,
                    )
                    cached = self.store.get_stage_cache(cache_key)
                except Exception as error:
                    LOG.warning(
                        "analysis cache lookup failed run_id=%s analyzer=%s error=%s",
                        request.run_id,
                        stage.analyzer_id,
                        type(error).__name__,
                    )
                    cached = None
                if cached is not None:
                    try:
                        self._validate_result(cached.result, request.snapshot, stage_context)
                    except Exception as error:
                        LOG.warning(
                            "analysis cache entry rejected run_id=%s analyzer=%s error=%s",
                            request.run_id,
                            stage.analyzer_id,
                            type(error).__name__,
                        )
                        try:
                            self.store.delete_stage_cache(cache_key)  # type: ignore[arg-type]
                        except Exception:
                            pass
                    else:
                        result = replace(
                            cached.result,
                            diagnostics=tuple(cached.result.diagnostics) + ("cache_hit",),
                        )
                        cache_hit = True
                        progress(1.0, "cache hit")
            try:
                if result is None:
                    result = analyzer.run(
                        request.snapshot,
                        stage_context,
                        request.cancellation,
                        progress,
                    )
                self._validate_result(result, request.snapshot, stage_context)
                if request.cancellation.is_cancelled:
                    raise AnalysisCancelled("analysis cancelled")
                with self._state_lock:
                    committed = self.store.complete_stage_success(
                        request.run_id,
                        stage.analyzer_id,
                        result,
                        self._now(),
                    )
                if not committed:
                    self._signal(request.run_id)
                    return
                completed_outputs[stage.analyzer_id] = dict(result.output)
                succeeded.add(stage.analyzer_id)
                if (
                    cache_key is not None
                    and cache_prerequisite_digest is not None
                    and not cache_hit
                    and not result.artifacts
                ):
                    try:
                        self.store.put_stage_cache(
                            cache_key,
                            analyzer_id=analyzer.analyzer_id,
                            analyzer_version=analyzer.version,
                            config_version=stage_context.config_version,
                            snapshot_fingerprint=snapshot_fingerprint(request.snapshot),
                            prerequisite_digest=cache_prerequisite_digest,
                            result=result,
                            now=self._now(),
                        )
                        self.store.prune_stage_cache(
                            self.max_cache_entries,
                            max_bytes=self.max_cache_bytes,
                        )
                    except Exception as error:
                        LOG.warning(
                            "analysis cache write failed run_id=%s analyzer=%s error=%s",
                            request.run_id,
                            stage.analyzer_id,
                            type(error).__name__,
                        )
            except Exception as error:
                error_type = type(error).__name__
                with self._state_lock:
                    committed = self.store.complete_stage_failure(
                        request.run_id,
                        stage.analyzer_id,
                        error_type=error_type,
                        diagnostics=(f"stage_failed:{error_type}",),
                        finished_at=self._now(),
                    )
                if not committed:
                    self._signal(request.run_id)
                    return
                failed.add(stage.analyzer_id)
                LOG.warning(
                    "analysis stage failed run_id=%s analyzer=%s error=%s",
                    request.run_id,
                    stage.analyzer_id,
                    error_type,
                )

        with self._state_lock:
            current = self.store.get_run(request.run_id)
            if current is None or current.status is not RunStatus.running:
                self._signal(request.run_id)
                return
            if not request.plan:
                status = RunStatus.succeeded
                diagnostics = ["no_analyzers"]
            elif succeeded and (failed or skipped):
                status = RunStatus.partial
                diagnostics = ["missing_stages:" + ",".join(sorted(failed | skipped))]
            elif failed or skipped:
                status = RunStatus.failed
                diagnostics = ["missing_stages:" + ",".join(sorted(failed | skipped))]
            else:
                status = RunStatus.succeeded
                diagnostics = []
            artifacts = tuple(
                artifact
                for stage_record in current.stages
                for artifact in stage_record.artifacts
            )
            finished = self.store.finish_run(
                request.run_id,
                status,
                diagnostics=tuple(diagnostics),
                artifacts=artifacts,
                finished_at=self._now(),
            )
        if not finished:
            self._signal(request.run_id)
            return
        self._apply_retention()
        self._signal(request.run_id)
        LOG.info(
            "analysis run finished run_id=%s status=%s",
            request.run_id,
            status.value,
        )

    def _progress_callback(self, run_id: str, analyzer_id: str):
        def report(value: float, message: str | None) -> None:
            if message is not None:
                message = message[:_MAX_PROGRESS_MESSAGE]
            with self._state_lock:
                self.store.update_stage_progress(run_id, analyzer_id, value, message=message)

        return report

    def _validate_result(
        self,
        result: AnalysisResult,
        snapshot: Snapshot,
        context: AnalysisContext,
    ) -> None:
        if not isinstance(result, AnalysisResult):
            raise AnalysisResultError("analyzer result must be an AnalysisResult")
        try:
            json.dumps(
                dict(result.output),
                ensure_ascii=False,
                sort_keys=True,
                allow_nan=False,
            )
        except (TypeError, ValueError) as error:
            raise AnalysisResultError("analyzer output is not JSON serializable") from error
        resolvable = _snapshot_evidence_ids(snapshot)
        unknown = [evidence_id for evidence_id in result.evidence_ids if evidence_id not in resolvable]
        if unknown:
            raise AnalysisResultError(f"unknown evidence IDs: {len(unknown)}")
        root = (context.workspace or self.workspace).resolve()
        for artifact in result.artifacts:
            candidate = (root / artifact.relative_path).resolve()
            if not candidate.is_relative_to(root) or not candidate.is_file():
                raise AnalysisResultError(f"artifact does not exist inside workspace: {artifact.kind}")
        for diagnostic in result.diagnostics:
            if not isinstance(diagnostic, str):
                raise AnalysisResultError("analyzer diagnostics must be strings")

    def _signal(self, run_id: str) -> None:
        with self._state_lock:
            event = self._events.pop(run_id, None)
            self._tokens.pop(run_id, None)
            if event is not None:
                event.set()
