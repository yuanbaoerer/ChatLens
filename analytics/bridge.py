"""Desktop host bridge for ChatLens analytics actions.

The pywebview hosts (``edge_app.py`` and ``app.py``) forward unknown actions to
``core.service.Service.call``.  This module keeps that host seam thin: it owns
the private analysis workspace, rebuilds the read-only SQLite source when the
connected archive changes, and dispatches to the already-tested
``WorkflowActions`` contract.  It contains no detector logic and starts no
HTTP server.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from analytics.adapters.base import ChatSourceAdapter
from analytics.adapters.sqlite_adapter import SqliteArchiveAdapter
from analytics.analysis_service import AnalysisService, AnalysisServiceClosed
from analytics.analyzer import AnalyzerRegistry, default_registry
from analytics.privacy import ensure_private_file
from analytics.provider_config import ProviderSettingsError, ProviderSettingsStore
from analytics.retention import RetentionPolicy
from analytics.service import WorkflowActions, WorkflowError, WorkflowService

SourceFactory = Callable[[Mapping[str, Any]], ChatSourceAdapter]
RegistryFactory = Callable[[], AnalyzerRegistry]
AnalysisFactory = Callable[..., AnalysisService]

LOG = logging.getLogger(__name__)

_ACTION_PREFIX = "chatlens_"
_RETENTION_FILE = "retention-policy.json"
_RETENTION_MIN_HOURS = 1
_RETENTION_MAX_HOURS = 168
_RETENTION_RETRY_SECONDS = 60
_CONNECT_REQUIRED = "请先连接微信或打开已有备份，再运行群聊分析"
_DEMO_UNAVAILABLE = "演示归档暂不支持群聊分析，请连接微信或打开已有备份"


def _default_source(library: Mapping[str, Any]) -> ChatSourceAdapter:
    return SqliteArchiveAdapter(library)


class _WorkflowSession:
    """In-flight reference lease for a live workflow/source pair."""

    def __init__(
        self,
        workflow: WorkflowService,
        actions: WorkflowActions,
        source: ChatSourceAdapter,
    ) -> None:
        self.workflow = workflow
        self.actions = actions
        self.source = source
        self.active = 0
        self.retired = False

    def close_resources(self) -> None:
        try:
            self.workflow.close()
        finally:
            close = getattr(self.source, "close", None)
            if callable(close):
                close()


class AnalyticsBridge:
    """Synchronous ``chatlens_*`` dispatcher used by the desktop service.

    ``library_provider`` is called for every dispatch so a connect, logout,
    demo switch or archive import is picked up without restarting the app.
    The analysis workspace and its persisted runs survive those switches; only
    the read-only source and preview cache are rebuilt.
    """

    def __init__(
        self,
        library_provider: Callable[[], Mapping[str, Any] | None],
        workspace: Path | str,
        *,
        source_factory: SourceFactory | None = None,
        registry_factory: RegistryFactory = default_registry,
        analysis_factory: AnalysisFactory = AnalysisService,
        retention_policy: RetentionPolicy | None = None,
        preview_ttl_seconds: float = 300.0,
        export_dir_provider: Callable[[], str | Path | None] | None = None,
    ) -> None:
        if not callable(library_provider):
            raise TypeError("library_provider must be callable")
        if not callable(registry_factory):
            raise TypeError("registry_factory must be callable")
        if not callable(analysis_factory):
            raise TypeError("analysis_factory must be callable")
        if retention_policy is not None and not isinstance(retention_policy, RetentionPolicy):
            raise TypeError("retention_policy must be a RetentionPolicy or None")
        if export_dir_provider is not None and not callable(export_dir_provider):
            raise TypeError("export_dir_provider must be callable or None")
        self._library_provider = library_provider
        self._workspace = Path(workspace).expanduser().resolve()
        self._source_factory = source_factory or _default_source
        self._registry_factory = registry_factory
        self._analysis_factory = analysis_factory
        self._retention_policy = retention_policy
        self._retention_schedule_hours: int | None = None
        self._last_retention_purge: datetime | None = None
        self._retention_retry_at: datetime | None = None
        self._retention_timer: threading.Timer | None = None
        self._preview_ttl_seconds = preview_ttl_seconds
        self._export_dir_provider = export_dir_provider
        self._lock = threading.RLock()
        self._analysis: AnalysisService | None = None
        self._provider_store: ProviderSettingsStore | None = None
        self._source: ChatSourceAdapter | None = None
        self._workflow: WorkflowService | None = None
        self._actions: WorkflowActions | None = None
        self._session: _WorkflowSession | None = None
        self._library_key: tuple[str, str, str] | None = None
        self._closed = False

    @property
    def workspace(self) -> Path:
        return self._workspace

    @property
    def analysis_service(self) -> AnalysisService | None:
        """Exposed for host shutdown/diagnostics; ``None`` before first use."""
        return self._analysis

    def dispatch(
        self,
        action: str,
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(action, str) or not action.startswith(_ACTION_PREFIX):
            raise WorkflowError("unsupported action")
        export_dir: Path | None = None
        export_payload: Mapping[str, Any] | None = None
        with self._lock:
            if self._closed:
                raise WorkflowError("群聊分析已关闭")
            if action.startswith("chatlens_retention_"):
                return self._dispatch_retention(action, payload)
            if action.startswith("chatlens_providers_"):
                return self._dispatch_providers(action, payload)
            if action in ("chatlens_cache_stats", "chatlens_cache_clear"):
                return self._dispatch_cache(action, payload)
            self._ensure_workflow()
            session = self._session
            if session is None:
                raise WorkflowError("群聊分析暂不可用")
            if action == "chatlens_export_save":
                export_dir = self._export_directory()
                export_payload = self._payload(payload)
            session.active += 1
        try:
            if action == "chatlens_export_save":
                assert export_dir is not None and export_payload is not None
                return session.actions.export_report_to(export_dir, export_payload)
            return session.actions.dispatch(action, payload)
        except AnalysisServiceClosed as error:
            raise WorkflowError("群聊分析已关闭") from error
        finally:
            should_close = False
            with self._lock:
                session.active -= 1
                if session.retired and session.active == 0:
                    should_close = True
            if should_close:
                try:
                    session.close_resources()
                except Exception as error:
                    LOG.warning(
                        "chatlens retired workflow close failed error=%s",
                        type(error).__name__,
                    )
    def close(self) -> None:
        """Stop accepting actions and release the analysis workspace lock."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._cancel_retention_timer()
            try:
                self._close_workflow()
            except Exception as error:
                LOG.warning(
                    "chatlens workflow close failed error=%s",
                    type(error).__name__,
                )
            finally:
                analysis, self._analysis = self._analysis, None
        if analysis is not None:
            analysis.close(wait=False)

    def _library(self) -> dict[str, Any]:
        library = self._library_provider()
        if not isinstance(library, Mapping) or not library:
            raise WorkflowError(_CONNECT_REQUIRED)
        return dict(library)

    @staticmethod
    def _payload(payload: Mapping[str, Any] | None) -> Mapping[str, Any]:
        if payload is None:
            return {}
        if not isinstance(payload, Mapping):
            raise WorkflowError("payload must be a mapping")
        return payload

    def _export_directory(self) -> Path:
        if self._export_dir_provider is None:
            raise WorkflowError("导出位置未配置")
        value = self._export_dir_provider()
        if not value:
            raise WorkflowError("请先在设置中选择导出位置")
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise WorkflowError("导出位置必须是绝对路径")
        return path

    def _ensure_analysis(self) -> AnalysisService:
        if self._analysis is None:
            policy, schedule, last_purge = self._load_retention_config()
            self._retention_schedule_hours = schedule
            self._last_retention_purge = last_purge
            self._analysis = self._analysis_factory(
                self._registry_factory(),
                self._workspace,
                retention_policy=policy,
            )
            self._schedule_retention_timer()
        return self._analysis

    @staticmethod
    def _parse_timestamp(value: Any) -> datetime | None:
        if not isinstance(value, str):
            return None
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(timezone.utc)

    def _load_retention_config(
        self,
    ) -> tuple[RetentionPolicy | None, int | None, datetime | None]:
        fallback = (self._retention_policy, None, None)
        path = self._workspace / _RETENTION_FILE
        if not path.exists():
            return fallback
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return fallback
        if not isinstance(payload, dict):
            return fallback
        value = payload.get("policy")
        if value is None:
            policy = None
        elif isinstance(value, Mapping):
            try:
                policy = RetentionPolicy(
                    max_age_days=value.get("max_age_days"),
                    max_runs=value.get("max_runs"),
                )
            except (TypeError, ValueError):
                return fallback
        else:
            return fallback
        schedule = payload.get("schedule_hours")
        if (
            isinstance(schedule, bool)
            or not isinstance(schedule, int)
            or not _RETENTION_MIN_HOURS <= schedule <= _RETENTION_MAX_HOURS
            or policy is None
        ):
            schedule = None
        last_purge = self._parse_timestamp(payload.get("last_purge_at"))
        return policy, schedule, last_purge

    def _write_retention_config(
        self,
        policy: RetentionPolicy | None,
        schedule_hours: int | None,
        last_purge: datetime | None,
    ) -> None:
        path = self._workspace / _RETENTION_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(
            json.dumps(
                {
                    "version": 2,
                    "policy": policy.to_dict() if policy is not None else None,
                    "schedule_hours": schedule_hours if policy is not None else None,
                    "last_purge_at": last_purge.isoformat() if last_purge is not None else None,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        ensure_private_file(temporary)
        os.replace(temporary, path)
        ensure_private_file(path)

    def _next_retention_purge(self, analysis: AnalysisService) -> datetime | None:
        if analysis.retention_policy is None or self._retention_schedule_hours is None:
            return None
        now = datetime.now(timezone.utc)
        base = self._last_retention_purge or now
        due = base + timedelta(hours=self._retention_schedule_hours)
        if self._retention_retry_at is not None and self._retention_retry_at > due:
            due = self._retention_retry_at
        return now + timedelta(seconds=1) if due <= now else due

    def _retention_status(self, analysis: AnalysisService) -> dict[str, Any]:
        status = analysis.retention_status()
        next_purge = self._next_retention_purge(analysis)
        status.update(
            {
                "schedule_hours": self._retention_schedule_hours,
                "last_purge_at": (
                    self._last_retention_purge.isoformat()
                    if self._last_retention_purge is not None
                    else None
                ),
                "next_purge_at": next_purge.isoformat() if next_purge is not None else None,
            }
        )
        return status

    def _cancel_retention_timer(self) -> None:
        timer, self._retention_timer = self._retention_timer, None
        if timer is not None:
            timer.cancel()

    def _schedule_retention_timer(self) -> None:
        self._cancel_retention_timer()
        analysis = self._analysis
        if self._closed or analysis is None or analysis.retention_policy is None:
            return
        if self._retention_schedule_hours is None:
            return
        next_purge = self._next_retention_purge(analysis)
        if next_purge is None:
            return
        delay = max(1.0, (next_purge - datetime.now(timezone.utc)).total_seconds())
        timer = threading.Timer(delay, self._retention_timer_fired)
        timer.daemon = True
        self._retention_timer = timer
        timer.start()

    def _retention_timer_fired(self) -> None:
        try:
            self.run_scheduled_retention()
        except Exception as error:
            LOG.warning(
                "scheduled retention purge failed error=%s",
                type(error).__name__,
            )
            with self._lock:
                if self._closed:
                    return
                self._retention_retry_at = (
                    datetime.now(timezone.utc) + timedelta(seconds=_RETENTION_RETRY_SECONDS)
                )
                self._schedule_retention_timer()

    def run_scheduled_retention(
        self,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            analysis = self._analysis
            if (
                self._closed
                or analysis is None
                or analysis.retention_policy is None
                or self._retention_schedule_hours is None
            ):
                return None
            moment = now or datetime.now(timezone.utc)
            result = analysis.purge_retention(now=moment)
            self._last_retention_purge = moment
            self._write_retention_config(
                analysis.retention_policy,
                self._retention_schedule_hours,
                moment,
            )
            self._retention_retry_at = None
            self._schedule_retention_timer()
            return {"result": result.to_dict(), "status": self._retention_status(analysis)}

    def _dispatch_retention(
        self,
        action: str,
        payload: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        # Demo browsing must not create or purge the analysis workspace.
        library = self._library_provider()
        if isinstance(library, Mapping) and library.get("demo"):
            raise WorkflowError(_DEMO_UNAVAILABLE)
        analysis = self._ensure_analysis()
        if action == "chatlens_retention_status":
            return self._retention_status(analysis)
        values = self._payload(payload)
        if action == "chatlens_retention_set":
            max_age = values.get("max_age_days")
            max_runs = values.get("max_runs")
            if max_age is None and max_runs is None:
                policy = None
            else:
                try:
                    policy = RetentionPolicy(max_age_days=max_age, max_runs=max_runs)
                except (TypeError, ValueError) as error:
                    raise WorkflowError(str(error)) from error
            schedule = (
                values.get("schedule_hours")
                if "schedule_hours" in values
                else self._retention_schedule_hours
            )
            if policy is None:
                schedule = None
            elif schedule is None:
                schedule = None
            elif (
                isinstance(schedule, bool)
                or not isinstance(schedule, int)
                or not _RETENTION_MIN_HOURS <= schedule <= _RETENTION_MAX_HOURS
            ):
                raise WorkflowError(
                    f"schedule_hours must be between {_RETENTION_MIN_HOURS} "
                    f"and {_RETENTION_MAX_HOURS} or null"
                )
            self._write_retention_config(policy, schedule, self._last_retention_purge)
            analysis.set_retention_policy(policy)
            self._retention_schedule_hours = schedule
            self._retention_retry_at = None
            self._schedule_retention_timer()
            return self._retention_status(analysis)
        if action == "chatlens_retention_purge":
            result = analysis.purge_retention()
            self._last_retention_purge = datetime.now(timezone.utc)
            self._write_retention_config(
                analysis.retention_policy,
                self._retention_schedule_hours,
                self._last_retention_purge,
            )
            self._retention_retry_at = None
            self._schedule_retention_timer()
            return {"result": result.to_dict(), "status": self._retention_status(analysis)}
        raise WorkflowError("unsupported action")


    def _dispatch_cache(
        self,
        action: str,
        payload: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        # Demo browsing must not create or inspect the analysis workspace.
        library = self._library_provider()
        if isinstance(library, Mapping) and library.get("demo"):
            raise WorkflowError(_DEMO_UNAVAILABLE)
        if payload is not None:
            self._payload(payload)
        analysis = self._ensure_analysis()
        if action == "chatlens_cache_stats":
            return analysis.cache_stats()
        if action == "chatlens_cache_clear":
            return analysis.clear_cache()
        raise WorkflowError("unsupported action")
    def _ensure_provider_store(self) -> ProviderSettingsStore:
        if self._provider_store is None:
            self._provider_store = ProviderSettingsStore(self._workspace)
        return self._provider_store

    def _dispatch_providers(
        self,
        action: str,
        payload: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        # Demo browsing must not create or read provider settings in the workspace.
        library = self._library_provider()
        if isinstance(library, Mapping) and library.get("demo"):
            raise WorkflowError(_DEMO_UNAVAILABLE)
        store = self._ensure_provider_store()
        if action == "chatlens_providers_status":
            return store.public_status()
        if action == "chatlens_providers_set":
            try:
                status = store.update(self._payload(payload))
            except ProviderSettingsError as error:
                raise WorkflowError(str(error)) from error
            self._close_workflow()
            return status
        if action in ("chatlens_providers_models", "chatlens_providers_test"):
            values = self._payload(payload)
            kind = values.get("kind")
            if not isinstance(kind, str):
                raise WorkflowError("kind must be 'generation', 'decision', or 'embedding'")
            config = values.get("config")
            try:
                if action == "chatlens_providers_models":
                    return store.fetch_models(kind, config)
                return store.test_provider(kind, config)
            except ProviderSettingsError as error:
                raise WorkflowError(str(error)) from error
        raise WorkflowError("unsupported action")

    def _ensure_workflow(self) -> None:
        library = self._library()
        if library.get("demo"):
            raise WorkflowError(_DEMO_UNAVAILABLE)
        root = library.get("root")
        if not isinstance(root, str) or not root.strip():
            raise WorkflowError(_CONNECT_REQUIRED)
        key = (
            os.path.normcase(os.path.abspath(os.path.expanduser(root))),
            str(library.get("wxid") or ""),
            str(library.get("account_dir") or ""),
        )
        if key == self._library_key and self._workflow is not None:
            return

        self._close_workflow()
        analysis = self._ensure_analysis()
        provider_store = self._ensure_provider_store()
        try:
            decision_provider, generation_provider = provider_store.build_providers()
            embedding_provider = provider_store.build_embedding_provider()
        except ProviderSettingsError as error:
            raise WorkflowError(str(error)) from error
        source = self._source_factory(library)
        try:
            workflow = WorkflowService(
                source,
                analysis,
                preview_ttl_seconds=self._preview_ttl_seconds,
                decision_provider=decision_provider,
                generation_provider=generation_provider,
                embedding_provider=embedding_provider,
            )
        except BaseException:
            close = getattr(source, "close", None)
            if callable(close):
                close()
            raise
        self._source = source
        self._workflow = workflow
        self._actions = WorkflowActions(workflow)
        self._session = _WorkflowSession(workflow, self._actions, source)
        self._library_key = key

    def _close_workflow(self) -> None:
        session, self._session = self._session, None
        self._workflow = None
        self._actions = None
        self._source = None
        self._library_key = None
        if session is not None:
            session.retired = True
            if session.active == 0:
                session.close_resources()
