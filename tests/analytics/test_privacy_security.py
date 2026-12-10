"""Cross-cutting CL-14 privacy, opt-in, isolation and secret tests."""
from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path

from analytics.analysis_service import AnalysisService
from analytics.analyzer import (
    AnalysisResult,
    AnalyzerRegistry,
    ArtifactRef,
    default_registry,
)
from analytics.models import GroupInfo
from analytics.privacy import (
    REDACTION_VERSION,
    ensure_private_directory,
    ensure_private_file,
    redact_text,
)
from analytics.service import (
    WorkflowConsentRequired,
    WorkflowOptions,
    WorkflowService,
    WorkflowUnavailable,
)
from tests.analytics.analysis_fakes import (
    GROUP,
    SyntheticAnalyzer,
    make_snapshot,
)


class _Adapter:
    def __init__(self, snapshot, group_name="Synthetic"):
        self.snapshot = snapshot
        self.group_name = group_name
        self.requests = []

    def list_groups(self):
        return [GroupInfo("synthetic-source", "synthetic-account", GROUP, self.group_name, 2)]

    def build_snapshot(self, group_id, time_range=None):
        if group_id != GROUP:
            raise KeyError(group_id)
        self.requests.append((group_id, time_range))
        return self.snapshot

    def iter_messages(self, group_id, time_range=None):
        raise NotImplementedError

    def page_messages(self, group_id, time_range=None, *, limit=100, after=None):
        raise NotImplementedError


class SecretRedactionTests(unittest.TestCase):
    def test_common_secret_shapes_are_redacted(self):
        cases = (
            ("AKIA" + "A" * 16, "[密钥]"),
            ("AIza" + "a" * 35, "[密钥]"),
            ("Authorization: Bearer abcdefghijklmnop", "[密钥]"),
            ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signature12345", "[密钥]"),
            ("api_key=SUPERSECRET12345", "[密钥]"),
            ("secret_key: SUPERSECRET12345", "[密钥]"),
            (
                "-----BEGIN RSA PRIVATE KEY----- MIIEowIBAAKCAQEA1234 "
                "-----END RSA PRIVATE KEY-----",
                "[密钥]",
            ),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw[:25]):
                redacted = redact_text(raw)
                self.assertIn(expected, redacted)
                self.assertNotIn("SUPERSECRET", redacted)

    def test_redaction_version_is_bumped(self):
        self.assertEqual(REDACTION_VERSION, "regex-v6")

    def test_existing_identifiers_still_redact(self):
        result = redact_text(
            "mail a@example.com phone 13800138000 wxid_secret "
            "https://example.com/x"
        )
        self.assertNotIn("a@example.com", result)
        self.assertNotIn("13800138000", result)
        self.assertNotIn("wxid_secret", result)
        self.assertNotIn("example.com", result)


@unittest.skipIf(os.name == "nt", "POSIX mode assertions do not apply on Windows")
class WorkspaceIsolationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.snapshot = make_snapshot()
        self.service = AnalysisService(
            AnalyzerRegistry((SyntheticAnalyzer("synthetic.privacy"),)),
            self.root / "workspace",
        )
        self.addCleanup(self.service.close)

    def test_workspace_run_and_database_are_owner_only(self):
        self.assertEqual(stat.S_IMODE(self.service.workspace.stat().st_mode), 0o700)
        run_id = self.service.submit(self.snapshot)
        self.service.wait(run_id, timeout=5)
        run_dir = self.service.run_workspace(run_id)
        self.assertEqual(stat.S_IMODE(run_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.service.store.db_path.stat().st_mode), 0o600)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(self.service.store.db_path) + suffix)
            if sidecar.exists():
                self.assertEqual(stat.S_IMODE(sidecar.stat().st_mode), 0o600)

    def test_quote_selection_recreates_run_directory_as_owner_only(self):
        workflow = WorkflowService(_Adapter(self.snapshot), self.service)
        self.addCleanup(workflow.close)
        preview = workflow.preview(GROUP)
        run_id = workflow.start(
            preview.preview_id,
            options=WorkflowOptions(consent=True),
        )
        workflow.analysis_service.wait(run_id, timeout=5)
        candidates = workflow.quote_candidates(run_id, limit=1)
        self.assertTrue(candidates)
        shutil.rmtree(workflow.analysis_service.run_workspace(run_id))
        workflow.save_quotes(run_id, [candidates[0].evidence_id])
        run_dir = workflow.analysis_service.run_workspace(run_id)
        self.assertEqual(stat.S_IMODE(run_dir.stat().st_mode), 0o700)
        self.assertEqual(
            stat.S_IMODE((run_dir / "selected-quotes.json").stat().st_mode),
            0o600,
        )

    def test_run_workspace_rejects_path_components(self):
        for run_id in ("..", ".", "../escape", "a/b", "a\\b", ""):
            with self.subTest(run_id=run_id):
                with self.assertRaises(ValueError):
                    self.service.run_workspace(run_id)

    def test_delete_run_removes_artifacts(self):
        def runner(context, snapshot):
            target = context.workspace / "artifact.txt"
            target.write_text("synthetic artifact", encoding="utf-8")
            return AnalysisResult(
                output={"analyzer": "synthetic.privacy"},
                evidence_ids=("message-1",),
                artifacts=(ArtifactRef("artifact.txt"),),
            )

        service = AnalysisService(
            AnalyzerRegistry((SyntheticAnalyzer("synthetic.privacy", runner=runner),)),
            self.root / "delete-workspace",
        )
        self.addCleanup(service.close)
        run_id = service.submit(self.snapshot)
        service.wait(run_id, timeout=5)
        run_dir = service.run_workspace(run_id)
        self.assertTrue((run_dir / "artifact.txt").is_file())
        self.assertTrue(service.delete_run(run_id))
        self.assertFalse(run_dir.exists())

    def test_helper_tightens_existing_modes(self):
        directory = self.root / "existing"
        directory.mkdir(mode=0o755)
        directory.chmod(0o755)
        ensure_private_directory(directory)
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        target = directory / "secret.txt"
        target.write_text("synthetic", encoding="utf-8")
        target.chmod(0o644)
        ensure_private_file(target)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)


class ConsentBindingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.snapshot = make_snapshot()
        self.analysis = AnalysisService(default_registry(), self.root / "analysis")
        self.addCleanup(self.analysis.close)
        self.workflow = WorkflowService(
            _Adapter(self.snapshot),
            self.analysis,
            preview_ttl_seconds=60,
        )
        self.addCleanup(self.workflow.close)

    def test_changed_data_scope_requires_new_preview(self):
        preview = self.workflow.preview(GROUP)
        with self.assertRaises(WorkflowConsentRequired):
            self.workflow.start(
                preview.preview_id,
                options=WorkflowOptions(consent=True, include_forward_children=True),
            )
        with self.assertRaises(WorkflowConsentRequired):
            self.workflow.start(
                preview.preview_id,
                options=WorkflowOptions(consent=True, ai_stages=("topics",)),
            )

    def test_export_filename_hides_group_identity(self):
        adapter = _Adapter(self.snapshot, group_name="Group alice@example.com")
        workflow = WorkflowService(adapter, self.analysis)
        self.addCleanup(workflow.close)
        preview = workflow.preview(GROUP)
        run_id = workflow.start(preview.preview_id, options=WorkflowOptions(consent=True))
        self.analysis.wait(run_id, timeout=10)
        result = workflow.export_report_to(
            run_id,
            self.root / "exports",
            format="json",
        )
        self.assertNotIn("alice@example.com", result["filename"])
        self.assertNotIn("Group", result["filename"])
        payload = json.loads(Path(result["path"]).read_text(encoding="utf-8"))
        self.assertEqual(payload["group_name"], "[群聊]")
        self.assertEqual(payload["group_id"], "[群聊ID]")

    def test_same_scope_starts_and_unavailable_stage_still_rejects(self):
        options = WorkflowOptions(consent=True, ai_stages=("topics",))
        preview = self.workflow.preview(GROUP, options=options)
        self.assertIn("requested_ai_stages_unavailable", preview.consent.warnings)
        with self.assertRaises(WorkflowUnavailable):
            self.workflow.start(preview.preview_id, options=options)

        scoped = WorkflowOptions(consent=True, include_forward_children=True)
        preview = self.workflow.preview(GROUP, options=scoped)
        run_id = self.workflow.start(preview.preview_id, options=scoped)
        record = self.analysis.wait(run_id, timeout=10)
        self.assertEqual(record.status.value, "succeeded")


class DisabledProviderOptInTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.snapshot = make_snapshot()

        class DisabledDecision:
            enabled = False
            provider_id = "disabled-jev"
            model_id = "disabled-model"
            version = "1"
            calls = 0

            def capabilities(self):
                raise AssertionError("disabled provider must not be queried")

            def evaluate(self, *args, **kwargs):
                raise AssertionError("disabled provider must not be called")

        self.decision = DisabledDecision()
        self.analysis = AnalysisService(default_registry(), self.root / "analysis")
        self.addCleanup(self.analysis.close)
        self.workflow = WorkflowService(
            _Adapter(self.snapshot),
            self.analysis,
            decision_provider=self.decision,
        )
        self.addCleanup(self.workflow.close)

    def test_disabled_provider_is_not_available_or_started(self):
        options = WorkflowOptions(consent=True, ai_stages=("jev",))
        preview = self.workflow.preview(GROUP, options=options)
        self.assertNotIn("jev", preview.consent.available_ai_stages)
        self.assertIn("requested_ai_stages_unavailable", preview.consent.warnings)
        with self.assertRaises(WorkflowUnavailable):
            self.workflow.start(preview.preview_id, options=options)


if __name__ == "__main__":
    unittest.main()
