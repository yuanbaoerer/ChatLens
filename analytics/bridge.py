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
import os
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from analytics.adapters.base import ChatSourceAdapter
from analytics.adapters.sqlite_adapter import SqliteArchiveAdapter
from analytics.analysis_service import AnalysisService
from analytics.analyzer import AnalyzerRegistry, default_registry
from analytics.privacy import ensure_private_file
from analytics.retention import RetentionPolicy
from analytics.service import WorkflowActions, WorkflowError, WorkflowService

SourceFactory = Callable[[Mapping[str, Any]], ChatSourceAdapter]
RegistryFactory = Callable[[], AnalyzerRegistry]
AnalysisFactory = Callable[..., AnalysisService]

_ACTION_PREFIX = "chatlens_"
_RETENTION_FILE = "retention-policy.json"
_CONNECT_REQUIRED = "请先连接微信或打开已有备份，再运行群聊分析"


def _default_source(library: Mapping[str, Any]) -> ChatSourceAdapter:
    return SqliteArchiveAdapter(library)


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
        self._preview_ttl_seconds = preview_ttl_seconds
        self._export_dir_provider = export_dir_provider
        self._lock = threading.RLock()
        self._analysis: AnalysisService | None = None
        self._source: ChatSourceAdapter | None = None
        self._workflow: WorkflowService | None = None
        self._actions: WorkflowActions | None = None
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
        with self._lock:
            if self._closed:
                raise WorkflowError("群聊分析已关闭")
            if action.startswith("chatlens_retention_"):
                return self._dispatch_retention(action, payload)
            self._ensure_workflow()
            actions = self._actions
            if actions is None:
                raise WorkflowError("群聊分析暂不可用")
            if action == "chatlens_export_save":
                return actions.export_report_to(
                    self._export_directory(),
                    self._payload(payload),
                )
            return actions.dispatch(action, payload)

    def close(self) -> None:
        """Stop accepting actions and release the analysis workspace lock."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._close_workflow()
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
            self._analysis = self._analysis_factory(
                self._registry_factory(),
                self._workspace,
                retention_policy=self._load_retention(),
            )
        return self._analysis

    def _load_retention(self) -> RetentionPolicy | None:
        path = self._workspace / _RETENTION_FILE
        if not path.exists():
            return self._retention_policy
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self._retention_policy
        policy = payload.get("policy") if isinstance(payload, dict) else None
        if policy is None:
            return None
        if not isinstance(policy, Mapping):
            return self._retention_policy
        try:
            return RetentionPolicy(
                max_age_days=policy.get("max_age_days"),
                max_runs=policy.get("max_runs"),
            )
        except (TypeError, ValueError):
            return self._retention_policy

    def _write_retention(self, policy: RetentionPolicy | None) -> None:
        path = self._workspace / _RETENTION_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(
            json.dumps(
                {
                    "version": 1,
                    "policy": policy.to_dict() if policy is not None else None,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        ensure_private_file(temporary)
        os.replace(temporary, path)
        ensure_private_file(path)

    def _dispatch_retention(
        self,
        action: str,
        payload: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        analysis = self._ensure_analysis()
        if action == "chatlens_retention_status":
            return analysis.retention_status()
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
            self._write_retention(policy)
            analysis.set_retention_policy(policy)
            return analysis.retention_status()
        if action == "chatlens_retention_purge":
            result = analysis.purge_retention()
            return {"result": result.to_dict(), "status": analysis.retention_status()}
        raise WorkflowError("unsupported action")

    def _ensure_workflow(self) -> None:
        library = self._library()
        if library.get("demo"):
            raise WorkflowError("演示归档暂不支持群聊分析，请连接微信或打开已有备份")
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
        source = self._source_factory(library)
        try:
            workflow = WorkflowService(
                source,
                analysis,
                preview_ttl_seconds=self._preview_ttl_seconds,
            )
        except BaseException:
            close = getattr(source, "close", None)
            if callable(close):
                close()
            raise
        self._source = source
        self._workflow = workflow
        self._actions = WorkflowActions(workflow)
        self._library_key = key

    def _close_workflow(self) -> None:
        workflow, self._workflow = self._workflow, None
        self._actions = None
        source, self._source = self._source, None
        self._library_key = None
        if workflow is not None:
            workflow.close()
        if source is not None:
            close = getattr(source, "close", None)
            if callable(close):
                close()
