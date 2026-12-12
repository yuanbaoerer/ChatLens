import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from analytics.adapters import SqliteArchiveAdapter
from analytics.bridge import AnalyticsBridge
from analytics.service import WorkflowConsentRequired, WorkflowError, WorkflowUnavailable
from tests.analytics.fixtures import GROUP, STAMP, sqlite_fixture


def iso(offset=0):
    return datetime.fromtimestamp(STAMP + offset, timezone.utc).isoformat()


class AnalyticsBridgeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.library = sqlite_fixture(self.root / "archive")
        self.exports = self.root / "exports"
        self.bridge = AnalyticsBridge(
            lambda: self.library,
            self.root / "workspace",
            export_dir_provider=lambda: self.exports,
        )
        self.addCleanup(self.bridge.close)

    def wait_for_run(self, run_id, timeout=10, bridge=None):
        target = bridge or self.bridge
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            view = target.dispatch("chatlens_status", {"run_id": run_id})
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

    def test_quote_picker_persists_and_exports_selected_quotes(self):
        _, run_id = self.start_run()
        self.assertEqual(self.wait_for_run(run_id)["status"], "succeeded")

        candidates = self.bridge.dispatch(
            "chatlens_quote_candidates",
            {"run_id": run_id, "limit": 10},
        )
        self.assertTrue(candidates["quotes"])
        quote = candidates["quotes"][0]
        self.assertTrue(quote["text"])
        self.assertEqual(quote["kind"], "text")

        saved = self.bridge.dispatch(
            "chatlens_quote_save",
            {"run_id": run_id, "evidence_ids": [quote["evidence_id"]]},
        )
        self.assertEqual(saved["evidence_ids"], [quote["evidence_id"]])
        self.assertEqual(saved["quotes"][0]["text"], quote["text"])

        report = self.bridge.dispatch("chatlens_report", {"run_id": run_id})
        self.assertEqual(report["selected_quotes"], saved["quotes"])

        exported = self.bridge.dispatch(
            "chatlens_export_report",
            {"run_id": run_id, "format": "json"},
        )
        payload = json.loads(exported["content"])
        self.assertEqual(
            payload["selected_quotes"][0]["text"],
            " ".join(quote["text"].split()),
        )
        self.assertNotIn("sender_pseudonym", payload["selected_quotes"][0])
        self.assertIn("text_redacted", payload["selected_quotes"][0])

        cleared = self.bridge.dispatch(
            "chatlens_quote_save",
            {"run_id": run_id, "evidence_ids": []},
        )
        self.assertEqual(cleared["quotes"], [])
        self.assertEqual(
            self.bridge.dispatch("chatlens_report", {"run_id": run_id})["selected_quotes"],
            [],
        )
        with self.assertRaisesRegex(WorkflowError, "unique, non-placeholder"):
            self.bridge.dispatch(
                "chatlens_quote_save",
                {"run_id": run_id, "evidence_ids": ["missing-evidence"]},
            )

    def test_period_actions_preview_an_explicit_week(self):
        start = datetime.fromtimestamp(STAMP, timezone.utc) - timedelta(days=30)
        end = start + timedelta(days=40)
        listed = self.bridge.dispatch(
            "chatlens_periods",
            {
                "kind": "week",
                "start": start.isoformat(),
                "end": end.isoformat(),
                "timezone_name": "Asia/Shanghai",
                "utc_offset_minutes": 480,
                "limit": 20,
            },
        )["periods"]
        self.assertTrue(listed)
        instant = datetime.fromtimestamp(STAMP, timezone.utc)
        period = next(
            item
            for item in listed
            if datetime.fromisoformat(item["time_range"]["start"]) <= instant
            < datetime.fromisoformat(item["time_range"]["end"])
        )
        preview = self.bridge.dispatch(
            "chatlens_period_preview",
            {
                "group_id": GROUP,
                "kind": "week",
                "anchor": period["start"],
                "timezone_name": "Asia/Shanghai",
                "utc_offset_minutes": 480,
            },
        )
        self.assertEqual(preview["period"]["key"], period["key"])
        self.assertTrue(preview["preview"]["preview_id"])
        self.assertGreater(preview["preview"]["coverage"]["total_top_level"], 0)

    def test_export_save_writes_authorized_directory(self):
        _, run_id = self.start_run()
        self.assertEqual(self.wait_for_run(run_id)["status"], "succeeded")

        first = self.bridge.dispatch(
            "chatlens_export_save",
            {"run_id": run_id, "format": "json"},
        )
        path = Path(first["path"])
        self.assertEqual(path.parent, self.exports.resolve())
        self.assertTrue(path.name.startswith("ChatLens-report-"))
        self.assertNotIn("Synthetic", path.name)
        self.assertTrue(path.name.endswith(".json"))
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["run_id"], run_id)
        self.assertEqual(payload["group_name"], "[群聊]")
        self.assertEqual(payload["group_id"], "[群聊ID]")

        second = self.bridge.dispatch(
            "chatlens_export_save",
            {"run_id": run_id, "format": "html"},
        )
        self.assertNotEqual(first["path"], second["path"])
        self.assertIn("ChatLens Report", Path(second["path"]).read_text(encoding="utf-8"))

    def test_export_save_requires_configured_directory(self):
        bridge = AnalyticsBridge(lambda: self.library, self.root / "workspace-no-export")
        self.addCleanup(bridge.close)
        preview = bridge.dispatch(
            "chatlens_preview",
            {"group_id": GROUP, "start": iso(), "end": iso(10)},
        )
        run_id = bridge.dispatch(
            "chatlens_start",
            {"preview_id": preview["preview_id"], "options": {"consent": True}},
        )["run_id"]
        self.wait_for_run(run_id, bridge=bridge)
        with self.assertRaisesRegex(WorkflowError, "导出位置"):
            bridge.dispatch("chatlens_export_save", {"run_id": run_id, "format": "json"})

    def test_retention_settings_persist_and_purge(self):
        status = self.bridge.dispatch("chatlens_retention_status")
        self.assertIsNone(status["policy"])
        self.assertIsNone(status["schedule_hours"])
        self.assertIsNone(status["next_purge_at"])
        self.assertEqual(status["runs"], 0)

        saved = self.bridge.dispatch(
            "chatlens_retention_set",
            {"max_age_days": 30, "max_runs": 50},
        )
        self.assertEqual(saved["policy"], {"max_age_days": 30, "max_runs": 50})
        self.assertIsNone(saved["schedule_hours"])

        _, first_run = self.start_run()
        self.assertEqual(self.wait_for_run(first_run)["status"], "succeeded")
        _, second_run = self.start_run()
        self.assertEqual(self.wait_for_run(second_run)["status"], "succeeded")
        self.assertEqual(
            self.bridge.dispatch("chatlens_retention_status")["runs"],
            2,
        )

        scheduled = self.bridge.dispatch(
            "chatlens_retention_set",
            {"max_runs": 1, "schedule_hours": 24},
        )
        self.assertEqual(scheduled["schedule_hours"], 24)
        self.assertIsNotNone(scheduled["next_purge_at"])
        purged = self.bridge.dispatch("chatlens_retention_purge")
        self.assertEqual(purged["result"]["deleted"], 1)
        self.assertEqual(purged["status"]["runs"], 1)
        self.assertEqual(purged["status"]["policy"], {"max_age_days": None, "max_runs": 1})
        self.assertEqual(purged["status"]["schedule_hours"], 24)
        self.assertIsNotNone(purged["status"]["last_purge_at"])
        self.assertIsNotNone(purged["status"]["next_purge_at"])

        self.bridge.analysis_service.close()
        self.bridge.close()
        reopened = AnalyticsBridge(lambda: None, self.root / "workspace")
        self.addCleanup(reopened.close)
        reopened_status = reopened.dispatch("chatlens_retention_status")
        self.assertEqual(reopened_status["policy"], {"max_age_days": None, "max_runs": 1})
        self.assertEqual(reopened_status["schedule_hours"], 24)
        self.assertEqual(reopened_status["runs"], 1)
        self.assertEqual(reopened_status["last_purge_at"], purged["status"]["last_purge_at"])

        later = datetime.now(timezone.utc) + timedelta(hours=1)
        scheduled_purge = reopened.run_scheduled_retention(now=later)
        self.assertIsNotNone(scheduled_purge)
        self.assertEqual(scheduled_purge["status"]["last_purge_at"], later.isoformat())

        with self.assertRaisesRegex(WorkflowError, "schedule_hours"):
            reopened.dispatch(
                "chatlens_retention_set",
                {"max_runs": 1, "schedule_hours": 0},
            )

        disabled = reopened.dispatch(
            "chatlens_retention_set",
            {"max_age_days": None, "max_runs": None, "schedule_hours": 24},
        )
        self.assertIsNone(disabled["policy"])
        self.assertIsNone(disabled["schedule_hours"])
        self.assertIsNone(disabled["next_purge_at"])

    def test_demo_and_missing_library_fail_closed(self):
        bridge = AnalyticsBridge(lambda: {"demo": True}, self.root / "demo-workspace")
        self.addCleanup(bridge.close)
        with self.assertRaisesRegex(WorkflowError, "演示归档"):
            bridge.dispatch("chatlens_groups")
        missing = AnalyticsBridge(lambda: None, self.root / "missing-workspace")
        self.addCleanup(missing.close)
        with self.assertRaisesRegex(WorkflowError, "请先连接"):
            missing.dispatch("chatlens_groups")

    def test_demo_retention_fails_without_creating_workspace(self):
        workspace = self.root / "demo-retention-workspace"
        bridge = AnalyticsBridge(lambda: {"demo": True}, workspace)
        self.addCleanup(bridge.close)
        with self.assertRaisesRegex(WorkflowError, "演示归档"):
            bridge.dispatch("chatlens_retention_status")
        self.assertFalse(workspace.exists())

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
        service.shutdown()
        with self.assertRaisesRegex(ValueError, "正在关闭"):
            service.call("chatlens_retention_status", {})

    def test_demo_providers_fail_without_creating_workspace(self):
        workspace = self.root / "demo-providers-workspace"
        bridge = AnalyticsBridge(lambda: {"demo": True}, workspace)
        self.addCleanup(bridge.close)
        with self.assertRaisesRegex(WorkflowError, "演示归档"):
            bridge.dispatch("chatlens_providers_status")
        with self.assertRaisesRegex(WorkflowError, "演示归档"):
            bridge.dispatch("chatlens_providers_models", {"kind": "generation"})
        with self.assertRaisesRegex(WorkflowError, "演示归档"):
            bridge.dispatch("chatlens_providers_test", {"kind": "generation"})
        self.assertFalse(workspace.exists())

    def test_png_export_save_and_banter_cache_through_bridge(self):
        _, run_id = self.start_run()
        self.assertEqual(self.wait_for_run(run_id)["status"], "succeeded")

        preview = self.bridge.dispatch(
            "chatlens_export_preview",
            {
                "run_id": run_id,
                "format": "png",
                "options": {"redact": True, "theme_mode": "dark", "accent": "blue"},
            },
        )
        self.assertEqual(preview["format"], "png")
        self.assertGreater(preview["estimated_bytes"], 1000)

        saved = self.bridge.dispatch(
            "chatlens_export_save",
            {
                "run_id": run_id,
                "format": "png",
                "options": {"redact": True, "theme_mode": "dark", "accent": "blue"},
            },
        )
        self.assertEqual(saved["format"], "png")
        png_path = Path(saved["path"])
        self.assertTrue(png_path.is_file())
        self.assertTrue(png_path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

        # Without configured generation provider, banter generation raises WorkflowUnavailable.
        with self.assertRaises(WorkflowUnavailable):
            self.bridge.dispatch(
                "chatlens_banter_generate",
                {"run_id": run_id, "style": "mars_rescue"},
            )

        calls: list[dict] = []

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                if self.path == "/v1/models":
                    encoded = json.dumps({"data": [{"id": "mock-banter"}, {"id": "glm-5"}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(encoded)))
                    self.end_headers()
                    self.wfile.write(encoded)
                    return
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                calls.append(body)
                if body.get("response_format", {}).get("type") == "json_object" and body.get("max_tokens") == 24:
                    content_obj: dict[str, object] = {"ok": True}
                else:
                    content_obj = {
                        "banter": "火星救援快讯：本群暂无高频重复，请继续保持克制交流。",
                    }
                payload = {
                    "id": "chatcmpl-1",
                    "model": "mock-banter",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(content_obj, ensure_ascii=False),
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 12, "total_tokens": 32},
                }
                encoded = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)

        status = self.bridge.dispatch(
            "chatlens_providers_set",
            {
                "generation": {
                    "enabled": True,
                    "profile": "openai-compatible",
                    "endpoint": f"http://127.0.0.1:{server.server_address[1]}/v1/chat/completions",
                    "model": "mock-banter",
                    "api_key": "local-test-key",
                },
            },
        )
        self.assertEqual(status["available_ai_stages"], ["objective_roast", "topics"])

        models_info = self.bridge.dispatch("chatlens_providers_models", {"kind": "generation"})
        self.assertEqual(models_info["models"], ["glm-5", "mock-banter"])
        test_info = self.bridge.dispatch("chatlens_providers_test", {"kind": "generation"})
        self.assertTrue(test_info["ok"])
        self.assertEqual(test_info["model_id"], "mock-banter")
        calls.clear()

        first = self.bridge.dispatch(
            "chatlens_banter_generate",
            {"run_id": run_id, "style": "mars_rescue"},
        )
        self.assertFalse(first["cached"])
        self.assertEqual(first["entry"]["style"], "mars_rescue")
        self.assertEqual(len(calls), 1)

        # Second call with same style hits banter-cache.json without calling provider.
        second = self.bridge.dispatch(
            "chatlens_banter_generate",
            {"run_id": run_id, "style": "mars_rescue"},
        )
        self.assertTrue(second["cached"])
        self.assertEqual(len(calls), 1)

        # force=True bypasses cache and calls provider again.
        third = self.bridge.dispatch(
            "chatlens_banter_generate",
            {"run_id": run_id, "style": "mars_rescue", "force": True},
        )
        self.assertFalse(third["cached"])
        self.assertEqual(len(calls), 2)

        report = self.bridge.dispatch("chatlens_report", {"run_id": run_id})
        self.assertEqual(report["banter"]["active_key"], "group:mars_rescue")
        self.assertIn("group:mars_rescue", report["banter"]["entries"])

    def test_bridge_routes_group_members_and_member_focus(self):
        members_res = self.bridge.dispatch("chatlens_group_members", {"group_id": GROUP})
        self.assertEqual(members_res["group_id"], GROUP)
        self.assertEqual(len(members_res["members"]), 2)
        pseudonyms = [item["sender_pseudonym"] for item in members_res["members"]]

        _preview, run_id = self.start_run(include_forward_children=False)
        view = self.wait_for_run(run_id)
        self.assertEqual(view["status"], "succeeded", view)

        focused = self.bridge.dispatch(
            "chatlens_member_focus",
            {"run_id": run_id, "focus_senders": [pseudonyms[0]]},
        )
        self.assertEqual(focused["focus_senders"], [pseudonyms[0]])
        self.assertEqual(focused["member_focus"]["selected_senders"], [pseudonyms[0]])

        report = self.bridge.dispatch("chatlens_report", {"run_id": run_id})
        self.assertEqual(report["member_focus"]["selected_senders"], [pseudonyms[0]])

        cleared = self.bridge.dispatch(
            "chatlens_member_focus",
            {"run_id": run_id, "focus_senders": []},
        )
        self.assertIsNone(cleared["member_focus"])

    def test_provider_budgets_enforced_per_run_across_bridge_runs(self):
        calls: list[dict] = []

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                calls.append(body)
                prompt_text = json.dumps(body.get("messages", []), ensure_ascii=False)
                if "banter" in prompt_text.lower() or "style" in prompt_text.lower() or "火星救援" in prompt_text:
                    content_obj: dict[str, object] = {
                        "banter": "火星救援快讯：本群暂无高频重复，请继续保持克制交流。",
                    }
                else:
                    import re
                    ev_match = re.search(r'"evidence_id":\s*"([^"]+)"', body["messages"][1]["content"])
                    ev_id = ev_match.group(1) if ev_match else ""
                    content_obj = {
                        "summary": "Group members chatted.",
                        "evidence_ids": [ev_id] if ev_id else [],
                    }
                payload = {
                    "id": "chatcmpl-budget",
                    "model": "mock-budget",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(content_obj, ensure_ascii=False),
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 12, "total_tokens": 32},
                }
                encoded = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)

        status = self.bridge.dispatch(
            "chatlens_providers_set",
            {
                "generation": {
                    "enabled": True,
                    "profile": "openai-compatible",
                    "endpoint": f"http://127.0.0.1:{server.server_address[1]}/v1/chat/completions",
                    "model": "mock-budget",
                    "api_key": "local-test-key",
                    "max_calls": 1,
                },
            },
        )
        self.assertEqual(status["generation"]["max_calls"], 1)

        _, first_run = self.start_run()
        self.assertEqual(self.wait_for_run(first_run)["status"], "succeeded")
        _, second_run = self.start_run()
        self.assertEqual(self.wait_for_run(second_run)["status"], "succeeded")

        # Two separate banter calls on max_calls=1 succeed because each gets a fresh per-run budget.
        first_banter = self.bridge.dispatch(
            "chatlens_banter_generate",
            {"run_id": first_run, "style": "mars_rescue"},
        )
        self.assertFalse(first_banter["cached"])
        second_banter = self.bridge.dispatch(
            "chatlens_banter_generate",
            {"run_id": second_run, "style": "mars_rescue"},
        )
        self.assertFalse(second_banter["cached"])
        self.assertEqual(len(calls), 2)

        # Within a single run, objective_roast needs >=2 calls and hits GenerationBudgetExceeded on max_calls=1.
        p = self.bridge.dispatch(
            "chatlens_preview",
            {
                "group_id": GROUP,
                "start": iso(),
                "end": iso(10),
                "options": {"ai_stages": ["objective_roast"]},
            },
        )
        roast_run = self.bridge.dispatch(
            "chatlens_start",
            {
                "preview_id": p["preview_id"],
                "options": {"consent": True, "ai_stages": ["objective_roast"]},
            },
        )["run_id"]
        self.assertEqual(self.wait_for_run(roast_run)["status"], "partial")
        roast_report = self.bridge.dispatch("chatlens_report", {"run_id": roast_run})
        self.assertEqual(roast_report["sections"]["objective_roast"]["status"], "failed")
        self.assertEqual(
            roast_report["sections"]["objective_roast"]["error_type"],
            "GenerationBudgetExceeded",
        )

    def test_stage_cache_actions_and_demo_fail_closed(self):
        empty = self.bridge.dispatch("chatlens_cache_stats")
        self.assertEqual(empty, {"entries": 0, "hits": 0, "total_bytes": 0})

        _, first_run = self.start_run()
        self.assertEqual(self.wait_for_run(first_run)["status"], "succeeded")
        _, second_run = self.start_run()
        self.assertEqual(self.wait_for_run(second_run)["status"], "succeeded")

        populated = self.bridge.dispatch("chatlens_cache_stats")
        self.assertGreaterEqual(populated["entries"], 1)
        self.assertGreaterEqual(populated["hits"], 1)
        self.assertGreater(populated["total_bytes"], 0)

        cleared = self.bridge.dispatch("chatlens_cache_clear")
        self.assertEqual(cleared["cleared_entries"], populated["entries"])
        self.assertEqual(cleared["entries"], 0)
        self.assertEqual(cleared["hits"], 0)
        self.assertEqual(cleared["total_bytes"], 0)

        demo_ws = self.root / "demo-cache-workspace"
        demo_bridge = AnalyticsBridge(lambda: {"demo": True}, demo_ws)
        self.addCleanup(demo_bridge.close)
        with self.assertRaisesRegex(WorkflowError, "演示归档"):
            demo_bridge.dispatch("chatlens_cache_stats")
        with self.assertRaisesRegex(WorkflowError, "演示归档"):
            demo_bridge.dispatch("chatlens_cache_clear")
        self.assertFalse(demo_ws.exists())

    def test_export_preview_and_media_preview_through_bridge(self):
        _, run_id = self.start_run()
        self.assertEqual(self.wait_for_run(run_id)["status"], "succeeded")

        fast_png = self.bridge.dispatch(
            "chatlens_export_preview",
            {
                "run_id": run_id,
                "format": "png",
                "options": {
                    "include_canonical_urls": True,
                    "title": "Bridge Title",
                    "redact_terms": ["Example"],
                },
            },
        )
        self.assertIsNone(fast_png["preview_data_url"])
        self.assertGreaterEqual(fast_png["estimated_bytes"], 32_000)
        self.assertIn("canonical_urls_included", fast_png["warnings"])

        full_png = self.bridge.dispatch(
            "chatlens_export_preview",
            {
                "run_id": run_id,
                "format": "png",
                "render_preview": True,
                "options": {"title": "Bridge Title"},
            },
        )
        self.assertIsNotNone(full_png["preview_data_url"])
        self.assertTrue(full_png["preview_data_url"].startswith("data:image/png;base64,"))

        report = self.bridge.dispatch("chatlens_report", {"run_id": run_id})
        evidence_id = report["repeaters"][0]["sample_evidence_ids"][0] if report["repeaters"] else "nonexistent"
        media_res = self.bridge.dispatch(
            "chatlens_media_preview",
            {"run_id": run_id, "evidence_id": evidence_id},
        )
        self.assertFalse(media_res["available"])
        self.assertIn(media_res["reason"], ("media_root_unavailable", "media_unavailable"))
        self.assertNotIn(str(self.library["root"]), json.dumps(media_res))

    def test_bridge_does_not_block_status_during_slow_preview(self):
        started = threading.Event()
        release = threading.Event()
        gate_preview = False

        class _BlockingSource:
            def __init__(self, library):
                self._lib = dict(library)

            def list_groups(self):
                with SqliteArchiveAdapter(self._lib) as adapter:
                    return adapter.list_groups()

            def build_snapshot(self, group_id, time_range=None):
                if gate_preview:
                    started.set()
                    release.wait(timeout=5)
                with SqliteArchiveAdapter(self._lib) as adapter:
                    return adapter.build_snapshot(group_id, time_range)

            def close(self):
                pass

        bridge = AnalyticsBridge(
            lambda: self.library,
            self.root / "workspace-nonblocking",
            source_factory=lambda lib: _BlockingSource(lib),
        )
        self.addCleanup(bridge.close)

        preview = bridge.dispatch("chatlens_preview", {"group_id": GROUP})
        run_id = bridge.dispatch(
            "chatlens_start",
            {"preview_id": preview["preview_id"], "options": {"consent": True}},
        )["run_id"]
        self.assertEqual(self.wait_for_run(run_id, bridge=bridge)["status"], "succeeded")

        gate_preview = True
        preview_result: dict[str, object] = {}
        preview_error: list[BaseException] = []

        def _slow_preview() -> None:
            try:
                preview_result["value"] = bridge.dispatch("chatlens_preview", {"group_id": GROUP})
            except BaseException as exc:
                preview_error.append(exc)

        worker = threading.Thread(target=_slow_preview, daemon=True)
        worker.start()
        self.assertTrue(started.wait(timeout=2))
        try:
            t_start = time.monotonic()
            status = bridge.dispatch("chatlens_status", {"run_id": run_id})
            elapsed = time.monotonic() - t_start
            self.assertEqual(status["status"], "succeeded")
            self.assertLess(elapsed, 0.5)
        finally:
            release.set()
            worker.join(timeout=5)
        self.assertEqual(preview_error, [])

        # Calling close() while a preview is in flight must not deadlock.
        started.clear()
        release.clear()
        close_errors: list[BaseException] = []

        def _slow_until_close() -> None:
            try:
                bridge.dispatch("chatlens_preview", {"group_id": GROUP})
            except BaseException as exc:
                close_errors.append(exc)

        in_flight = threading.Thread(target=_slow_until_close, daemon=True)
        in_flight.start()
        self.assertTrue(started.wait(timeout=2))
        try:
            t_close = time.monotonic()
            bridge.close()
            self.assertLess(time.monotonic() - t_close, 0.5)
        finally:
            release.set()
            in_flight.join(timeout=5)
        self.assertIn("value", preview_result)

    def test_bridge_wires_opt_in_embedding_provider(self):
        seen_posts: list[tuple[dict[str, str], dict]] = []

        class _EmbHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                if self.path == "/v1/models":
                    body = json.dumps({
                        "data": [{"id": "nomic-embed-text", "type": "embedding", "api": {"embeddings": {}}}],
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                headers = {k.lower(): v for k, v in self.headers.items()}
                seen_posts.append((headers, payload))
                texts = list(payload.get("input") or [])
                data = [
                    {"index": idx, "embedding": [1.0, float(idx + 1)]}
                    for idx in range(len(texts))
                ]
                body = json.dumps({"data": data}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), _EmbHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), thread.join(timeout=2), server.server_close()))
        base = f"http://127.0.0.1:{server.server_port}"

        status = self.bridge.dispatch(
            "chatlens_providers_set",
            {
                "embedding": {
                    "enabled": True,
                    "profile": "ollama-local",
                    "endpoint": f"{base}/v1",
                    "model": "nomic-embed-text",
                    "extra_headers": {"X-Trace": "bridge-emb"},
                },
            },
        )
        self.assertIn("embedding", status["available_ai_stages"])
        self.assertEqual(status["embedding"]["endpoint"], f"{base}/v1/embeddings")

        models = self.bridge.dispatch("chatlens_providers_models", {"kind": "embedding"})
        self.assertEqual(models["models"], ["nomic-embed-text"])

        probe = self.bridge.dispatch("chatlens_providers_test", {"kind": "embedding"})
        self.assertTrue(probe["ok"])
        self.assertEqual(seen_posts[-1][0].get("x-trace"), "bridge-emb")
        self.assertEqual(seen_posts[-1][1]["input"], ["ping"])
        seen_posts.clear()

        # Default run without ai_stages=["embedding"] stays offline.
        _, offline_run = self.start_run()
        self.assertEqual(self.wait_for_run(offline_run)["status"], "succeeded")
        self.assertEqual(seen_posts, [])

        # Opt-in embedding run calls the configured endpoint with extra_headers.
        preview = self.bridge.dispatch(
            "chatlens_preview",
            {
                "group_id": GROUP,
                "options": {"ai_stages": ["embedding"]},
            },
        )
        self.assertTrue(preview["consent"]["network_required"])
        self.assertIn("ollama-local:nomic-embed-text", preview["consent"]["providers"])
        run_id = self.bridge.dispatch(
            "chatlens_start",
            {
                "preview_id": preview["preview_id"],
                "options": {"consent": True, "ai_stages": ["embedding"]},
            },
        )["run_id"]
        self.assertEqual(self.wait_for_run(run_id)["status"], "succeeded")
        self.assertTrue(seen_posts)
        self.assertEqual(seen_posts[-1][0].get("x-trace"), "bridge-emb")
