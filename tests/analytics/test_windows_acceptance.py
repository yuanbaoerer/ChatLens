"""Synthetic tests for the CL-15 Windows acceptance runner."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "windows_acceptance.py"
SPEC = importlib.util.spec_from_file_location("windows_acceptance_cl15", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
ACCEPTANCE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = ACCEPTANCE
SPEC.loader.exec_module(ACCEPTANCE)


class WindowsAcceptanceTests(unittest.TestCase):
    def test_dry_run_plan_is_json_and_includes_manual_checks(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = ACCEPTANCE.main(["--dry-run"])
        self.assertEqual(code, 0)
        payload = json.loads(output.getvalue())
        self.assertTrue(payload["dry_run"])
        names = [step["name"] for step in payload["steps"]]
        self.assertIn("analytics-tests", names)
        self.assertIn("frontend-tests", names)
        self.assertIn("frontend-build", names)
        self.assertIn("host-self-check", names)
        self.assertIn("package-build", names)
        self.assertIn("manual_checks", payload)
        self.assertTrue(payload["manual_checks"])

    def test_skip_flags_reduce_the_plan(self):
        steps = ACCEPTANCE.build_steps(
            skip_tests=True,
            skip_frontend=True,
            include_installer=True,
        )
        names = [step.name for step in steps]
        self.assertNotIn("analytics-tests", names)
        self.assertNotIn("frontend-tests", names)
        self.assertNotIn("frontend-build", names)
        self.assertIn("host-self-check", names)
        self.assertIn("package-build", names)
        self.assertIn("installer-build", names)

    def test_run_step_reports_pass_and_failure(self):
        def passing(command, **_kwargs):
            return SimpleNamespace(returncode=0, stdout="ok\n", stderr="")

        def failing(command, **_kwargs):
            return SimpleNamespace(returncode=7, stdout="partial\n", stderr="boom\n")

        step = ACCEPTANCE.Step("synthetic", ("synthetic-command",), windows_only=False)
        passed = ACCEPTANCE.run_step(step, runner=passing)
        self.assertEqual(passed.status, "pass")
        self.assertEqual(passed.exit_code, 0)
        failed = ACCEPTANCE.run_step(step, runner=failing)
        self.assertEqual(failed.status, "fail")
        self.assertEqual(failed.exit_code, 7)
        self.assertIn("boom", failed.output_tail)

    def test_run_step_handles_missing_command(self):
        def missing(command, **_kwargs):
            raise FileNotFoundError(command[0])

        result = ACCEPTANCE.run_step(
            ACCEPTANCE.Step("missing", ("missing-command",), windows_only=False),
            runner=missing,
        )
        self.assertEqual(result.status, "fail")
        self.assertEqual(result.exit_code, 127)
        self.assertEqual(result.error, "command_not_found")

    def test_selfcheck_validation(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        good = root / "good.json"
        good.write_text(json.dumps({"ok": True}), encoding="utf-8")
        self.assertEqual(ACCEPTANCE.validate_selfcheck(good), (True, None))
        bad = root / "bad.json"
        bad.write_text(json.dumps({"ok": False}), encoding="utf-8")
        self.assertEqual(ACCEPTANCE.validate_selfcheck(bad), (False, "selfcheck_not_ok"))
        broken = root / "broken.json"
        broken.write_text("{", encoding="utf-8")
        self.assertFalse(ACCEPTANCE.validate_selfcheck(broken)[0])

    def test_complete_requires_no_skipped_required_steps(self):
        report = ACCEPTANCE.AcceptanceReport(platform={}, started_at="2026-01-01T00:00:00+00:00")
        report.steps.append(ACCEPTANCE.StepResult(
            name="required",
            status="skip",
            exit_code=None,
            duration_seconds=0.0,
            command="synthetic",
            required=True,
        ))
        self.assertTrue(report.ok)
        self.assertFalse(report.complete)
        self.assertIn("required", json.dumps(report.to_dict()))

        optional = ACCEPTANCE.AcceptanceReport(platform={}, started_at="2026-01-01T00:00:00+00:00")
        optional.steps.append(ACCEPTANCE.StepResult(
            name="optional",
            status="skip",
            exit_code=None,
            duration_seconds=0.0,
            command="synthetic",
            required=False,
        ))
        self.assertTrue(optional.complete)

    def test_release_identity_is_fork_specific_and_updates_disabled(self):
        checks = ACCEPTANCE.release_identity()
        self.assertTrue(checks["fork_app_id"])
        self.assertTrue(checks["fork_urls"])
        self.assertTrue(checks["isolated_install_dir"])
        self.assertTrue(checks["fork_assets"])
        self.assertTrue(checks["updates_disabled"])
        self.assertTrue(checks["fork_repository_default"])
        self.assertTrue(all(checks.values()))

    def test_repository_license_files(self):
        checks = ACCEPTANCE.required_license_files()
        self.assertTrue(checks["license"])
        self.assertTrue(checks["third_party_notices"])
        self.assertTrue(checks["third_party_licenses"])
        self.assertTrue(checks["upstream_source_url"])

    @unittest.skipIf(os.name == "nt", "non-Windows guard is not applicable")
    def test_non_windows_host_exits_without_running(self):
        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            code = ACCEPTANCE.main(["--output", "unused.json"])
        self.assertEqual(code, 2)
        self.assertIn("Windows", output.getvalue())


if __name__ == "__main__":
    unittest.main()
