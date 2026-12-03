"""Desktop host bridge for ChatLens analytics actions.

The pywebview hosts (``edge_app.py`` and ``app.py``) forward unknown actions to
``core.service.Service.call``.  This module keeps that host seam thin: it owns
the private analysis workspace, rebuilds the read-only SQLite source when the
connected archive changes, and dispatches to the already-tested
``WorkflowActions`` contract.  It contains no detector logic and starts no
HTTP server.
"""
from __future__ import annotations

import os
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from analytics.adapters.base import ChatSourceAdapter
from analytics.adapters.sqlite_adapter import SqliteArchiveAdapter
from analytics.analysis_service import AnalysisService
from analytics.analyzer import AnalyzerRegistry, default_registry
from analytics.retention import RetentionPolicy
from analytics.service import WorkflowActions, WorkflowError, WorkflowService

SourceFactory = Callable[[Mapping[str, Any]], ChatSourceAdapter]
RegistryFactory = Callable[[], AnalyzerRegistry]
AnalysisFactory = Callable[..., AnalysisService]

_ACTION_PREFIX = "chatlens_"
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
    ) -> None:
        if not callable(library_provider):
            raise TypeError("library_provider must be callable")
        if not callable(registry_factory):
            raise TypeError("registry_factory must be callable")
        if not callable(analysis_factory):
            raise TypeError("analysis_factory must be callable")
        if retention_policy is not None and not isinstance(retention_policy, RetentionPolicy):
            raise TypeError("retention_policy must be a RetentionPolicy or None")
        self._library_provider = library_provider
        self._workspace = Path(workspace).expanduser().resolve()
        self._source_factory = source_factory or _default_source
        self._registry_factory = registry_factory
        self._analysis_factory = analysis_factory
        self._retention_policy = retention_policy
        self._preview_ttl_seconds = preview_ttl_seconds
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
            self._ensure_workflow()
            actions = self._actions
            if actions is None:
                raise WorkflowError("群聊分析暂不可用")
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
        if self._analysis is None:
            self._analysis = self._analysis_factory(
                self._registry_factory(),
                self._workspace,
                retention_policy=self._retention_policy,
            )
        source = self._source_factory(library)
        try:
            workflow = WorkflowService(
                source,
                self._analysis,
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
