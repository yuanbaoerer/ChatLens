"""Synthetic tests for CL-17 deterministic stage caching and invalidation."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from analytics.analysis_service import AnalysisService
from analytics.analysis_store import RunStore
from analytics.analyzer import (
    AnalysisContext,
    AnalysisResult,
    Analyzer,
    AnalyzerRegistry,
    Cancellation,
    ProgressReporter,
)
from analytics.cache import analyzer_cache_key, snapshot_fingerprint
from analytics.models import Message, Snapshot
from analytics.snapshot import SnapshotBuilder

STAMP = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
GROUP = "synthetic@chatroom"


class CountingAnalyzer(Analyzer):
    analyzer_id = "synthetic.counting"
    version = "1"
    cacheable = True

    def __init__(
        self,
        analyzer_id: str = "synthetic.counting",
        *,
        version: str = "1",
        cacheable: bool = True,
        prerequisites: tuple[str, ...] = (),
        value: str = "one",
    ) -> None:
        self.analyzer_id = analyzer_id
        self.version = version
        self.cacheable = cacheable
        self.prerequisites = prerequisites
        self.value = value
        self.calls = 0

    def run(self, snapshot, context, cancellation, progress):
        self.calls += 1
        evidence_ids = (snapshot.messages[0].message_id,) if snapshot.messages else ()
        return AnalysisResult(
            output={"analyzer": self.analyzer_id, "value": self.value},
            evidence_ids=evidence_ids,
        )


def build_snapshot(text: str = "hello", *, extra: bool = False, remove: bool = False) -> Snapshot:
    builder = SnapshotBuilder(
        source_id="synthetic-source",
        account_scope="synthetic-account",
        group_id=GROUP,
    )
    if not remove:
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id=GROUP,
            message_id="m1",
            sender_pseudonym="u_a",
            sent_at=STAMP,
            kind="text",
            text=text,
        ))
    if extra:
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id=GROUP,
            message_id="m2",
            sender_pseudonym="u_b",
            sent_at=STAMP,
            kind="text",
            text="extra",
        ))
    return builder.build()


class CacheKeyTests(unittest.TestCase):
    def test_snapshot_content_changes_invalidate_fingerprint(self):
        base = build_snapshot("one")
        same = build_snapshot("one")
        edited = build_snapshot("two")
        inserted = build_snapshot("one", extra=True)
        deleted = build_snapshot("one", remove=True)
        self.assertEqual(snapshot_fingerprint(base), snapshot_fingerprint(same))
        self.assertNotEqual(snapshot_fingerprint(base), snapshot_fingerprint(edited))
        self.assertNotEqual(snapshot_fingerprint(base), snapshot_fingerprint(inserted))
        self.assertNotEqual(snapshot_fingerprint(base), snapshot_fingerprint(deleted))

    def test_key_includes_version_config_and_prerequisite_output(self):
        snapshot = build_snapshot()
        analyzer = CountingAnalyzer(prerequisites=("upstream",))
        context = AnalysisContext(
            config_version="cfg-1",
            config={"threshold": 1},
            stage_outputs={"upstream": {"value": "a"}},
        )
        first = analyzer_cache_key(analyzer, context, snapshot)
        self.assertEqual(first, analyzer_cache_key(analyzer, context, snapshot))
        self.assertNotEqual(
            first,
            analyzer_cache_key(analyzer, AnalysisContext(
                config_version="cfg-1",
                config={"threshold": 2},
                stage_outputs={"upstream": {"value": "a"}},
            ), snapshot),
        )
        self.assertNotEqual(
            first,
            analyzer_cache_key(analyzer, AnalysisContext(
                config_version="cfg-1",
                config={"threshold": 1},
                stage_outputs={"upstream": {"value": "b"}},
            ), snapshot),
        )
        analyzer.version = "2"
        self.assertNotEqual(first, analyzer_cache_key(analyzer, context, snapshot))

    def test_non_cacheable_analyzer_has_no_key(self):
        analyzer = CountingAnalyzer(cacheable=False)
        with self.assertRaises(ValueError):
            analyzer_cache_key(analyzer, AnalysisContext(), build_snapshot())


class AnalysisCacheTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.analyzer = CountingAnalyzer()
        self.service = AnalysisService(
            AnalyzerRegistry((self.analyzer,)),
            self.root / "workspace",
        )
        self.addCleanup(self.service.close)

    def run_once(self, snapshot, *, context=None, service=None):
        service = service or self.service
        run_id = service.submit(snapshot, context)
        return service.wait(run_id, timeout=10)

    def stage(self, record):
        return next(stage for stage in record.stages if stage.analyzer_id == self.analyzer.analyzer_id)

    def test_same_snapshot_reuses_cache_and_restart_survives(self):
        snapshot = build_snapshot()
        first = self.run_once(snapshot)
        self.assertNotIn("cache_hit", self.stage(first).diagnostics)
        second = self.run_once(snapshot)
        self.assertIn("cache_hit", self.stage(second).diagnostics)
        self.assertEqual(self.analyzer.calls, 1)
        stats = self.service.store.cache_stats()
        self.assertEqual(stats["entries"], 1)
        self.assertEqual(stats["hits"], 1)
        first_output = self.stage(first).output
        second_output = self.stage(second).output
        self.assertEqual(first_output, second_output)

        self.service.close()
        restarted_analyzer = CountingAnalyzer()
        restarted = AnalysisService(
            AnalyzerRegistry((restarted_analyzer,)),
            self.root / "workspace",
        )
        self.addCleanup(restarted.close)
        record = self.run_once(snapshot, service=restarted)
        self.assertIn("cache_hit", self.stage(record).diagnostics)
        self.assertEqual(restarted_analyzer.calls, 0)

    def test_edit_insert_delete_and_version_invalidate(self):
        self.run_once(build_snapshot("one"))
        self.run_once(build_snapshot("two"))
        self.run_once(build_snapshot("one", extra=True))
        self.run_once(build_snapshot("one", remove=True))
        self.assertEqual(self.analyzer.calls, 4)

        snapshot = build_snapshot("three")
        self.run_once(snapshot)
        self.analyzer.version = "2"
        self.run_once(snapshot)
        self.assertEqual(self.analyzer.calls, 6)

    def test_config_change_invalidates(self):
        snapshot = build_snapshot()
        self.run_once(snapshot, context=AnalysisContext(config_version="v1", config={"x": 1}))
        self.run_once(snapshot, context=AnalysisContext(config_version="v1", config={"x": 2}))
        self.assertEqual(self.analyzer.calls, 2)

    def test_non_cacheable_and_disabled_cache_run_each_time(self):
        uncached = CountingAnalyzer(analyzer_id="synthetic.uncached", cacheable=False)
        service = AnalysisService(
            AnalyzerRegistry((uncached,)),
            self.root / "uncached",
        )
        self.addCleanup(service.close)
        for _ in range(2):
            run_id = service.submit(build_snapshot())
            service.wait(run_id, timeout=10)
        self.assertEqual(uncached.calls, 2)

        disabled = AnalysisService(
            AnalyzerRegistry((CountingAnalyzer(analyzer_id="synthetic.disabled"),)),
            self.root / "disabled",
            cache_enabled=False,
        )
        self.addCleanup(disabled.close)
        for _ in range(2):
            run_id = disabled.submit(build_snapshot())
            disabled.wait(run_id, timeout=10)
        self.assertEqual(disabled.registry.get("synthetic.disabled").calls, 2)

    def test_default_text_analyzer_hits_cache_across_identical_rebuilds(self):
        from analytics.analyzers.text_links import TextLinkDuplicateAnalyzer

        service = AnalysisService(
            AnalyzerRegistry((TextLinkDuplicateAnalyzer(),)),
            self.root / "text-cache",
        )
        self.addCleanup(service.close)
        snapshot = build_snapshot("same text")
        rebuild = build_snapshot("same text")
        self.assertEqual(snapshot.snapshot_id, rebuild.snapshot_id)
        records = []
        for current in (snapshot, rebuild):
            run_id = service.submit(current)
            service.wait(run_id, timeout=10)
            records.append(service.store.get_run(run_id))
        self.assertNotIn("cache_hit", records[0].stages[0].diagnostics)
        self.assertIn("cache_hit", records[1].stages[0].diagnostics)
        self.assertEqual(records[0].stages[0].output, records[1].stages[0].output)
        self.assertEqual(service.store.cache_stats()["entries"], 1)

    def test_prerequisite_change_invalidates_downstream(self):
        upstream = CountingAnalyzer(analyzer_id="synthetic.upstream", value="a")
        downstream = CountingAnalyzer(
            analyzer_id="synthetic.downstream",
            prerequisites=("synthetic.upstream",),
        )
        service = AnalysisService(
            AnalyzerRegistry((upstream, downstream)),
            self.root / "chain",
        )
        self.addCleanup(service.close)
        snapshot = build_snapshot()
        for _ in range(2):
            run_id = service.submit(snapshot)
            service.wait(run_id, timeout=10)
        self.assertEqual(upstream.calls, 1)
        self.assertEqual(downstream.calls, 1)

        upstream.version = "2"
        upstream.value = "b"
        record_id = service.submit(snapshot)
        service.wait(record_id, timeout=10)
        self.assertEqual(upstream.calls, 2)
        self.assertEqual(downstream.calls, 2)


class CacheStoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = RunStore(self.root / "store")

    def test_idempotent_put_and_prune(self):
        result = AnalysisResult(output={"value": 1}, evidence_ids=("m1",))
        for _ in range(2):
            self.store.put_stage_cache(
                "key-1",
                analyzer_id="a",
                analyzer_version="1",
                config_version="v1",
                snapshot_fingerprint="snap",
                prerequisite_digest="pre",
                result=result,
            )
        self.assertEqual(self.store.cache_stats(), {"entries": 1, "hits": 0})
        self.store.put_stage_cache(
            "key-2",
            analyzer_id="a",
            analyzer_version="1",
            config_version="v1",
            snapshot_fingerprint="snap",
            prerequisite_digest="pre",
            result=result,
        )
        self.store.put_stage_cache(
            "key-3",
            analyzer_id="a",
            analyzer_version="1",
            config_version="v1",
            snapshot_fingerprint="snap",
            prerequisite_digest="pre",
            result=result,
        )
        self.assertEqual(self.store.prune_stage_cache(2), 1)
        self.assertEqual(self.store.cache_stats()["entries"], 2)

    def test_corrupt_entry_is_dropped(self):
        self.store.put_stage_cache(
            "key-1",
            analyzer_id="a",
            analyzer_version="1",
            config_version="v1",
            snapshot_fingerprint="snap",
            prerequisite_digest="pre",
            result=AnalysisResult(),
        )
        with closing(sqlite3.connect(self.store.db_path)) as connection, connection:
            connection.execute("UPDATE stage_cache SET result_json = '{' WHERE cache_key = 'key-1'")
        self.assertIsNone(self.store.get_stage_cache("key-1"))
        self.assertEqual(self.store.cache_stats()["entries"], 0)


if __name__ == "__main__":
    unittest.main()
