"""Synthetic tests for explicit run-retention settings."""
from __future__ import annotations

import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from analytics.analysis_service import AnalysisService
from analytics.analyzer import AnalysisResult, Analyzer, AnalyzerRegistry
from analytics.retention import RetentionPolicy, RetentionPurgeResult
from tests.analytics.analysis_fakes import SyntheticAnalyzer, make_snapshot

STAMP = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


class BlockingAnalyzer(Analyzer):
    analyzer_id = "synthetic.blocking"
    version = "1"

    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()

    def run(self, snapshot, context, cancellation, progress):
        self.started.set()
        self.release.wait(timeout=10)
        return AnalysisResult(output={"ok": True})


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.snapshot = make_snapshot()

    def service(self, policy=None, *, clock=None, registry=None):
        service = AnalysisService(
            registry or AnalyzerRegistry((SyntheticAnalyzer("synthetic.retention"),)),
            self.root / f"workspace-{len(list(self.root.iterdir()))}",
            retention_policy=policy,
            clock=clock,
        )
        self.addCleanup(service.close)
        return service

    def run_ids(self, service, count):
        ids = []
        for _ in range(count):
            run_id = service.submit(self.snapshot)
            service.wait(run_id, timeout=10)
            ids.append(run_id)
        return ids

    def test_max_runs_keeps_newest_and_deletes_workspaces(self):
        service = self.service(RetentionPolicy(max_runs=2))
        ids = self.run_ids(service, 4)
        self.assertEqual(len(service.store.list_runs()), 2)
        self.assertFalse(service.run_workspace(ids[0]).exists())
        self.assertFalse(service.run_workspace(ids[1]).exists())
        self.assertTrue(service.run_workspace(ids[2]).exists())
        self.assertTrue(service.run_workspace(ids[3]).exists())

    def test_max_age_uses_created_at_and_injected_clock(self):
        current = [STAMP]
        service = self.service(
            RetentionPolicy(max_age_days=1),
            clock=lambda: current[0],
        )
        first = service.submit(self.snapshot)
        service.wait(first, timeout=10)
        current[0] = STAMP + timedelta(days=2)
        second = service.submit(self.snapshot)
        service.wait(second, timeout=10)
        self.assertEqual([run.run_id for run in service.store.list_runs()], [second])
        self.assertFalse(service.run_workspace(first).exists())

    def test_active_runs_are_never_deleted(self):
        blocking = BlockingAnalyzer()
        service = self.service(registry=AnalyzerRegistry((blocking,)))
        run_id = service.submit(self.snapshot)
        self.assertTrue(blocking.started.wait(timeout=5))
        result = service.purge_retention(RetentionPolicy(max_runs=1))
        self.assertEqual(result.deleted, 0)
        self.assertEqual(result.skipped_active, 1)
        blocking.release.set()
        service.wait(run_id, timeout=10)
        self.assertIsNotNone(service.store.get_run(run_id))

    def test_explicit_policy_without_service_setting(self):
        service = self.service()
        ids = self.run_ids(service, 2)
        result = service.purge_retention(RetentionPolicy(max_runs=1))
        self.assertEqual(result.deleted, 1)
        self.assertEqual(result.deleted_run_ids, (ids[0],))
        self.assertEqual([run.run_id for run in service.store.list_runs()], [ids[1]])

    def test_startup_applies_policy_to_existing_runs(self):
        workspace = self.root / "startup"
        service = AnalysisService(
            AnalyzerRegistry((SyntheticAnalyzer("synthetic.retention"),)),
            workspace,
        )
        ids = self.run_ids(service, 3)
        service.close()
        restarted = AnalysisService(
            AnalyzerRegistry((SyntheticAnalyzer("synthetic.retention"),)),
            workspace,
            retention_policy=RetentionPolicy(max_runs=1),
        )
        self.addCleanup(restarted.close)
        self.assertEqual([run.run_id for run in restarted.store.list_runs()], [ids[-1]])
        self.assertFalse(restarted.run_workspace(ids[0]).exists())

    def test_no_policy_is_a_noop_and_result_serializes(self):
        service = self.service()
        self.run_ids(service, 1)
        result = service.purge_retention()
        self.assertEqual(result, RetentionPurgeResult((), 0, 0, 0, 0))
        self.assertEqual(result.to_dict()["deleted"], 0)

    def test_purge_retention_sweeps_orphan_run_dirs_and_keeps_valid_and_files(self):
        service = self.service()
        ids = self.run_ids(service, 2)
        runs_root = service.workspace / "runs"
        orphan = runs_root / "orphan-dir-123"
        orphan.mkdir(parents=True, exist_ok=True)
        (orphan / "stale.json").write_text("{}", encoding="utf-8")
        non_dir = runs_root / "marker.txt"
        non_dir.write_text("ignore", encoding="utf-8")
        (service.run_workspace(ids[1]) / "keep.txt").write_text("valid", encoding="utf-8")

        result = service.purge_retention(RetentionPolicy(max_runs=1))
        self.assertEqual(result.deleted, 1)
        self.assertFalse(orphan.exists())
        self.assertTrue(non_dir.is_file())
        self.assertTrue(service.run_workspace(ids[1]).is_dir())

    def test_invalid_policy(self):
        with self.assertRaises(ValueError):
            RetentionPolicy()
        with self.assertRaises(ValueError):
            RetentionPolicy(max_runs=0)
        with self.assertRaises(ValueError):
            RetentionPolicy(max_age_days=10000)


if __name__ == "__main__":
    unittest.main()
