import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from analytics.adapters import SqliteArchiveAdapter
from analytics.bridge import AnalyticsBridge
from analytics.service import WorkflowConsentRequired, WorkflowError
from tests.analytics.fixtures import GROUP, STAMP, sqlite_fixture


def iso(offset=0):
    return datetime.fromtimestamp(STAMP + offset, timezone.utc).isoformat()


class AnalyticsBridgeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.library = sqlite_fixture(self.root / "archive")
        self.bridge = AnalyticsBridge(lambda: self.library, self.root / "workspace")
        self.addCleanup(self.bridge.close)

    def wait_for_run(self, run_id, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            view = self.bridge.dispatch("chatlens_status", {"run_id": run_id})
            if view["status"] in ("succeeded", "partial", "failed", "cancelled", "interrupted"):
                return view
            time.sleep(0.02)
        self.fail("analysis run did not finish")

    def start_run(self, *, include_forward_children=True):
        preview = self.bridge.dispatch(
            "chatlens_preview",
            {
                "group_id": GROUP,
                "start": iso(),
                "end": iso(10),
                "options": {"include_forward_children": include_forward_children},
            },
        )
        run_id = self.bridge.dispatch(
            "chatlens_start",
            {
                "preview_id": preview["preview_id"],
                "options": {
                    "consent": True,
                    "include_forward_children": include_forward_children,
                },
            },
        )["run_id"]
        return preview, run_id

    def test_groups_preview_and_consent_are_bounded(self):
        groups = self.bridge.dispatch("chatlens_groups")
        self.assertEqual([group["group_id"] for group in groups["groups"]], [GROUP])

        preview = self.bridge.dispatch(
            "chatlens_preview",
            {"group_id": GROUP, "start": iso(), "end": iso(10)},
        )
        self.assertEqual(preview["group"]["group_id"], GROUP)
        self.assertGreater(preview["coverage"]["total_top_level"], 0)
        self.assertEqual(preview["coverage"]["timezone"], "Asia/Shanghai")
        self.assertIn("not_requested_media", preview["coverage"]["flags"])
        self.assertTrue(preview["consent"]["required"])
        self.assertFalse(preview["consent"]["network_required"])
        self.assertEqual(preview["consent"]["destination"], "local_device")

        with self.assertRaises(WorkflowConsentRequired):
            self.bridge.dispatch(
                "chatlens_start",
                {"preview_id": preview["preview_id"], "options": {"consent": False}},
            )

    def test_run_report_and_evidence(self):
        preview, run_id = self.start_run()
        view = self.wait_for_run(run_id)
        self.assertEqual(view["status"], "succeeded", view)
        self.assertEqual(view["progress"], 1.0)

        report = self.bridge.dispatch("chatlens_report", {"run_id": run_id})
        self.assertEqual(report["group_id"], GROUP)
        self.assertEqual(report["snapshot_id"], preview["snapshot_id"])
        self.assertIn("overall", report["repetition"])
        self.assertIn("by_type", report["repetition"])
        self.assertIsNotNone(report["activity"])

        with SqliteArchiveAdapter(self.library) as source:
            snapshot = source.build_snapshot(GROUP)
        records = self.bridge.dispatch(
            "chatlens_evidence",
            {
                "run_id": run_id,
                "evidence_ids": [snapshot.messages[0].message_id],
                "context_window": 1,
                "redact": True,
            },
        )["records"]
        self.assertEqual(len(records), 1)
        self.assertTrue(records[0]["found"])
        self.assertEqual(records[0]["sender_pseudonym"][:2], "u_")

    def test_library_switch_rebuilds_only_the_source(self):
        roots = []

        def factory(library):
            roots.append(library["root"])
            return SqliteArchiveAdapter(library)

        second = sqlite_fixture(self.root / "archive-two")
        bridge = AnalyticsBridge(lambda: self.library, self.root / "workspace-two", source_factory=factory)
        self.addCleanup(bridge.close)
        first_groups = bridge.dispatch("chatlens_groups")
        self.library = second
        second_groups = bridge.dispatch("chatlens_groups")
        self.assertEqual(len(roots), 2)
        self.assertNotEqual(
            first_groups["groups"][0]["source_id"],
            second_groups["groups"][0]["source_id"],
        )

    def test_demo_and_missing_library_fail_closed(self):
        bridge = AnalyticsBridge(lambda: {"demo": True}, self.root / "demo-workspace")
        self.addCleanup(bridge.close)
        with self.assertRaisesRegex(WorkflowError, "演示归档"):
            bridge.dispatch("chatlens_groups")
        missing = AnalyticsBridge(lambda: None, self.root / "missing-workspace")
        self.addCleanup(missing.close)
        with self.assertRaisesRegex(WorkflowError, "请先连接"):
            missing.dispatch("chatlens_groups")

    def test_unknown_action_and_closed_bridge(self):
        with self.assertRaisesRegex(WorkflowError, "unsupported action"):
            self.bridge.dispatch("groups")
        with self.assertRaisesRegex(WorkflowError, "unsupported action"):
            self.bridge.dispatch("chatlens_unknown")
        self.bridge.close()
        with self.assertRaisesRegex(WorkflowError, "已关闭"):
            self.bridge.dispatch("chatlens_groups")

    @unittest.skipUnless(os.name == "nt", "core.service is a Windows desktop host")
    def test_desktop_service_routes_chatlens_actions(self):
        from core.service import Service

        service = Service(self.root / "assets", self.root / "appdata")
        self.addCleanup(service.shutdown)
        service.library = dict(self.library)
        groups = service.call("chatlens_groups", {})
        self.assertEqual([group["group_id"] for group in groups["groups"]], [GROUP])
        with self.assertRaisesRegex(WorkflowError, "unsupported action"):
            service.call("chatlens_unknown", {})
