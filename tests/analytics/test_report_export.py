"""Synthetic tests for CL-12 redacted HTML/JSON report export and XSS safety."""
from __future__ import annotations

import base64
import io
import json
import os
import stat
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image
from unittest import mock

from analytics.analysis_service import AnalysisService
from analytics.analyzer import default_registry
from analytics.models import LinkMeta, MediaQuality, MediaRef, MediaRole, MediaStatus, Message
from analytics.reporting.export import (
    ExportOptions,
    export_report_html,
    export_report_json,
    export_report_png,
    preview_export,
    sanitize_report_for_export,
    write_report_export,
)
from analytics.reporting.report import ReportComposer
from analytics.snapshot import SnapshotBuilder

STAMP = datetime(2026, 2, 1, 10, 0, 0, tzinfo=timezone.utc)


class ReportExportTests(unittest.TestCase):
    def _compose_report(self):
        builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-export",
            timezone_name="Asia/Shanghai",
        )
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-export",
            message_id="m-1",
            sender_pseudonym="u_alice_secret",
            sent_at=STAMP,
            kind="link",
            text="https://secret.example.org/private?token=abc",
            link_meta=LinkMeta(url="https://secret.example.org/private?token=abc", title="Doc"),
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-export",
            message_id="m-2",
            sender_pseudonym="u_bob_secret",
            sent_at=STAMP,
            kind="link",
            text="https://secret.example.org/private?token=abc",
            link_meta=LinkMeta(url="https://secret.example.org/private?token=abc", title="Doc 2"),
        ))
        h = "c" * 64
        for idx, sender in enumerate(("u_alice_secret", "u_bob_secret"), start=3):
            builder.add_message(Message(
                source_id="synthetic-source",
                account_scope="synthetic-account",
                group_id="g-export",
                message_id=f"m-{idx}",
                sender_pseudonym=sender,
                sent_at=STAMP,
                kind="image",
                text="",
                media_refs=(MediaRef(
                    media_id=f"med-{idx}",
                    kind="image",
                    relative_path="assets/private_meme.png",
                    content_hash=h,
                    role=MediaRole.main,
                    quality=MediaQuality.original,
                    status=MediaStatus.readable,
                ),),
            ))
        snapshot = builder.build()

        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        service = AnalysisService(default_registry(), tmp / "ws")
        self.addCleanup(service.close)
        run_id = service.submit(snapshot)
        record = service.wait(run_id, timeout=10)
        return ReportComposer().compose(
            record,
            snapshot=snapshot,
            group_name='Group <script>alert(1)</script>',
            summary_output={
                "objective": '<img src=x onerror=alert(1)> Contact alice@example.com for details.',
                "roast": "Check 13800138000 for updates <script>bad()</script>.",
                "topics": [{"label": '"><script>evil()</script>', "summary": "ok", "evidence_ids": ["m-1"]}],
                "claims": [{"text": "Links were repeated.", "fact_ids": ["F1"], "evidence_ids": ["m-1"]}],
                "quotes": [{
                    "evidence_id": "m-1",
                    "text": "<script>quote</script> alice@example.com",
                    "sender_pseudonym": "u_alice_secret",
                    "sent_at": STAMP.isoformat(),
                    "kind": "text",
                    "truncated": False,
                }],
                "facts": [],
                "evidence_ids": ["m-1"],
                "coverage": {},
                "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
                "model_ids": ["mock-v1"],
                "prompt_versions": {},
                "prompt_hashes": {},
                "diagnostics": [],
            },
            topic_output={
                "topics": [{"label": "<b>Topic</b> u_alice_secret", "count": 1, "evidence_ids": ["m-1"]}],
                "coverage": {},
                "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
                "model_ids": ["mock-v1"],
                "prompt_versions": {},
                "prompt_hashes": {},
                "diagnostics": [],
            },
            disabled_ai_stages=("jev",),
        )

    def test_default_export_redacts_pseudonyms_urls_images_and_escapes_html(self):
        report = self._compose_report()
        preview = preview_export(report, format="html")
        self.assertTrue(preview.redact)
        self.assertIn("member_pseudonyms", preview.excluded_data)
        self.assertIn("raw_images", preview.excluded_data)
        self.assertIn("canonical_urls", preview.excluded_data)
        self.assertIn("pseudonymization_is_not_anonymization_review_before_sharing", preview.warnings)
        self.assertGreater(preview.estimated_bytes, 0)

        exported_json = export_report_json(report)
        default_payload = json.loads(exported_json)
        self.assertEqual(default_payload["group_id"], "[群聊ID]")
        self.assertEqual(default_payload["group_name"], "[群聊]")
        self.assertIn("group_identity", default_payload["export_metadata"]["excluded_data"])
        self.assertNotIn("Group <script>alert(1)</script>", exported_json)
        self.assertNotIn("u_alice_secret", exported_json)
        self.assertNotIn("u_bob_secret", exported_json)
        self.assertNotIn("assets/private_meme.png", exported_json)
        self.assertNotIn("secret.example.org", exported_json)
        self.assertNotIn("alice@example.com", exported_json)
        self.assertNotIn("13800138000", exported_json)
        self.assertNotIn("u_alice_secret", exported_json)
        self.assertIn("member_#1", exported_json)
        self.assertIn("[链接]", exported_json)
        self.assertIn("[邮箱]", exported_json)
        self.assertIn("text_redacted", exported_json)

        exported_html = export_report_html(report)
        self.assertIn("Content-Security-Policy", exported_html)
        self.assertNotIn("<script>", exported_html)
        self.assertNotIn("<img ", exported_html)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", exported_html)
        self.assertIn("&lt;script&gt;", exported_html)
        self.assertNotIn("u_alice_secret", exported_html)
        self.assertNotIn("assets/private_meme.png", exported_html)
        self.assertNotIn("secret.example.org", exported_html)

    def test_unredacted_export_still_excludes_member_pseudonyms_by_default(self):
        report = replace(
            self._compose_report(),
            selected_quotes=(
                {
                    "evidence_id": "m-1",
                    "text": "<script>quote</script> alice@example.com",
                    "sender_pseudonym": "u_alice_secret",
                    "sent_at": STAMP.isoformat(),
                    "kind": "text",
                    "truncated": False,
                },
            ),
        )
        exported = json.loads(
            export_report_json(report, ExportOptions(redact=False))
        )
        self.assertIn("member_pseudonyms", exported["export_metadata"]["excluded_data"])
        self.assertNotIn("sender_pseudonym", exported["narrative"]["quotes"][0])
        self.assertNotIn("sender_pseudonym", exported["selected_quotes"][0])
        self.assertEqual(
            exported["selected_quotes"][0]["text"],
            "<script>quote</script> alice@example.com",
        )
        self.assertNotIn("text_redacted", exported["selected_quotes"][0])

        exported_html = export_report_html(report, ExportOptions(redact=False))
        self.assertIn("&lt;script&gt;quote&lt;/script&gt;", exported_html)
        self.assertNotIn("<script>quote</script>", exported_html)

        with_pseudonyms = json.loads(
            export_report_json(
                report,
                ExportOptions(redact=False, include_member_pseudonyms=True),
            )
        )
        self.assertEqual(
            with_pseudonyms["narrative"]["quotes"][0]["sender_pseudonym"],
            "u_alice_secret",
        )
        self.assertEqual(
            with_pseudonyms["selected_quotes"][0]["sender_pseudonym"],
            "u_alice_secret",
        )

    def test_opt_in_toggles_and_safe_file_write(self):
        report = self._compose_report()
        opts = ExportOptions(
            redact=True,
            include_member_pseudonyms=True,
            include_raw_images=True,
            include_canonical_urls=True,
            include_group_identity=True,
        )
        exported_json = export_report_json(report, opts)
        exported_payload = json.loads(exported_json)
        self.assertEqual(exported_payload["group_id"], "g-export")
        self.assertIn("Group <script>alert(1)</script>", exported_payload["group_name"])
        self.assertIn("group_identity_included", exported_payload["export_metadata"]["warnings"])
        self.assertIn("u_alice_secret", exported_json)
        self.assertIn("assets/private_meme.png", exported_json)
        self.assertIn("https://secret.example.org/private?token=abc", exported_json)
        self.assertIn("<script>quote</script> [邮箱]", exported_json)
        self.assertIn("text_redacted", exported_json)

        exact_json = export_report_json(
            report,
            ExportOptions(redact=False, include_member_pseudonyms=True),
        )
        self.assertIn("<script>quote</script> alice@example.com", exact_json)
        self.assertNotIn("text_redacted", exact_json)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_path, file_preview = write_report_export(report, root, "report.html", format="html")
            self.assertTrue(out_path.is_file())
            self.assertEqual(file_preview.format, "html")
            with self.assertRaises(ValueError):
                write_report_export(report, root, "../escape.html", format="html")

    def test_png_poster_export_and_banter_pseudonym_masking(self):
        report = self._compose_report()
        banter_report = replace(
            report,
            banter={
                "styles": [{"id": "mars_rescue", "label": "火星救援播报"}],
                "active_key": "member:u_bob_secret:mars_rescue",
                "entries": {
                    "member:u_bob_secret:mars_rescue": {
                        "key": "member:u_bob_secret:mars_rescue",
                        "style": "mars_rescue",
                        "style_label": "火星救援播报",
                        "target_type": "member",
                        "target_sender": "u_bob_secret",
                        "text": "u_bob_secret 复读 2 次，附带 alice@example.com 与 https://secret.example.org/x。",
                    },
                },
            },
        )

        sanitized = sanitize_report_for_export(banter_report, ExportOptions(redact=True))
        entry = sanitized["banter"]["entries"]["member:u_bob_secret:mars_rescue"]
        self.assertEqual(entry["target_sender"], "member_#2")
        self.assertNotIn("u_bob_secret", entry["text"])
        self.assertIn("member_#2", entry["text"])
        self.assertIn("[邮箱]", entry["text"])
        self.assertIn("[链接]", entry["text"])

        preview = preview_export(
            banter_report,
            format="png",
            options=ExportOptions(theme_mode="dark", accent="cyan"),
        )
        self.assertEqual(preview.format, "png")
        self.assertGreater(preview.estimated_bytes, 1000)

        png_bytes = export_report_png(
            banter_report,
            ExportOptions(theme_mode="dark", accent="cyan"),
        )
        self.assertTrue(png_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
        with Image.open(io.BytesIO(png_bytes)) as rendered:
            self.assertEqual(rendered.width, 1080)
            self.assertGreaterEqual(rendered.height, 900)
            self.assertLessEqual(rendered.height, 4800)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            png_path, png_prev = write_report_export(
                banter_report,
                root,
                "poster.png",
                format="png",
            )
            self.assertTrue(png_path.is_file())
            self.assertEqual(png_prev.format, "png")
            self.assertTrue(png_path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

        # Deterministic report without narrative/topics renders cleanly.
        minimal_report = replace(report, narrative=None, topics=None, banter=None, repeaters=())
        minimal_png = export_report_png(minimal_report)
        self.assertTrue(minimal_png.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_member_focus_export_masks_pseudonyms_and_urls(self):
        builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-export-focus",
            timezone_name="Asia/Shanghai",
        )
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-export-focus",
            message_id="m-1",
            sender_pseudonym="u_alice_secret",
            sent_at=STAMP,
            kind="link",
            text="https://secret.example.org/private?token=abc",
            link_meta=LinkMeta(url="https://secret.example.org/private?token=abc", title="Doc"),
        ))
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="g-export-focus",
            message_id="m-2",
            sender_pseudonym="u_bob_secret",
            sent_at=STAMP,
            kind="link",
            text="https://secret.example.org/private?token=abc",
            link_meta=LinkMeta(url="https://secret.example.org/private?token=abc", title="Doc 2"),
        ))
        snapshot = builder.build()
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        service = AnalysisService(default_registry(), tmp / "ws")
        self.addCleanup(service.close)
        run_id = service.submit(snapshot)
        record = service.wait(run_id, timeout=10)
        report = ReportComposer().compose(
            record,
            snapshot=snapshot,
            focus_senders=("u_alice_secret", "u_bob_secret"),
        )
        self.assertIsNotNone(report.member_focus)
        exported_json = export_report_json(report, ExportOptions(redact=True, include_member_pseudonyms=False))
        self.assertNotIn("u_alice_secret", exported_json)
        self.assertNotIn("u_bob_secret", exported_json)
        self.assertNotIn("secret.example.org", exported_json)
        parsed = json.loads(exported_json)
        self.assertEqual(parsed["report_version"], "cl-12-v2")
        self.assertEqual(parsed["member_focus"]["clusters"][0]["extra_label"], "[链接]")
        self.assertEqual(parsed["member_focus"]["pairwise_overlap"][0]["left_sender"], "member_#1")
        self.assertEqual(parsed["member_focus"]["pairwise_overlap"][0]["right_sender"], "member_#2")

        exported_html = export_report_html(
            report,
            ExportOptions(redact=True, include_member_pseudonyms=False),
        )
        self.assertIn("Member Focus (Group Context)", exported_html)
        self.assertIn("member_#1", exported_html)
        self.assertIn("[链接]", exported_html)
        self.assertNotIn("u_alice_secret", exported_html)
        self.assertNotIn("u_bob_secret", exported_html)
        self.assertNotIn("secret.example.org", exported_html)

    def test_member_focus_export_renders_all_members_and_truncation_notes(self):
        members = [
            {
                "sender_pseudonym": f"u_export_member_{index}",
                "total_messages": 1,
                "eligible_messages": 1,
                "analyzed_messages": 1,
                "group_repeat_count": 0,
                "group_duplicate_rate": 0.0,
                "self_repeat_count": 0,
                "with_selected_repeat_count": 0,
                "against_others_repeat_count": 0,
                "by_kind": {"text": 0},
                "short_phrase_repeats": 0,
                "sample_evidence_ids": [],
            }
            for index in range(21)
        ]
        member_focus = {
            "mode": "group_context",
            "selected_senders": [item["sender_pseudonym"] for item in members],
            "summary": {
                "selected_member_count": 21,
                "selected_top_level_messages": 21,
                "selected_eligible_messages": 21,
                "selected_analyzed_messages": 21,
                "group_repeat_messages": 1,
                "group_duplicate_rate": 1 / 21,
                "repeated_others_messages": 0,
                "repeated_within_selected_messages": 1,
                "internal_duplicate_messages": 1,
                "internal_duplicate_rate": 1 / 21,
                "shared_clusters": 1,
                "cross_member_shared_clusters": 1,
                "short_phrase_repeats": 0,
                "by_kind": {"text": 1},
                "pairwise_skipped": False,
                "pairwise_truncated": True,
                "clusters_truncated": True,
            },
            "members": members,
            "pairwise_overlap": [{
                "left_sender": "u_export_member_0",
                "right_sender": "u_export_member_1",
                "shared_clusters": 1,
                "shared_occurrences": 2,
                "by_kind": {"text": 1},
                "sample_evidence_ids": [],
            }],
            "clusters": [{
                "cluster_id": "export-limit-cluster",
                "kind": "text",
                "relation": "exact_duplicate",
                "scope": "within_selected",
                "occurrence_count": 2,
                "selected_occurrence_count": 2,
                "selected_repeat_count": 1,
                "selected_senders": ["u_export_member_0", "u_export_member_1"],
                "unique_sender_count": 2,
                "extra_label": None,
                "first_seen": None,
                "last_seen": None,
                "sample_evidence_ids": [],
            }],
        }
        report = replace(self._compose_report(), member_focus=member_focus)

        exported_html = export_report_html(
            report,
            ExportOptions(redact=True, include_member_pseudonyms=False),
        )
        self.assertIn("member_#21", exported_html)
        self.assertIn("Only the first 30 pairwise overlaps are shown.", exported_html)
        self.assertIn("Only the first 20 related duplicate clusters are shown.", exported_html)

        skipped_focus = {
            **member_focus,
            "summary": {
                **member_focus["summary"],
                "pairwise_skipped": True,
                "pairwise_truncated": False,
            },
            "pairwise_overlap": [],
        }
        skipped_html = export_report_html(
            replace(report, member_focus=skipped_focus),
            ExportOptions(redact=True, include_member_pseudonyms=False),
        )
        self.assertIn(
            "Pairwise overlap is not calculated when more than 10 members are selected.",
            skipped_html,
        )


    def test_unredacted_export_without_canonical_urls_masks_urls_and_updates_policy(self):
        base = self._compose_report()
        member_focus = {
            "selected_senders": ["u_alice_secret"],
            "summary": {
                "selected_count": 1,
                "selected_messages": 2,
                "selected_duplicate_messages": 1,
                "group_repeat_messages": 1,
                "internal_duplicate_messages": 0,
                "pairwise_skipped": False,
                "pairwise_truncated": False,
            },
            "members": [],
            "pairwise_overlap": [],
            "clusters": [{
                "cluster_id": "lnk-focus-1",
                "kind": "link",
                "relation": "canonical_url",
                "scope": "cross_group",
                "occurrence_count": 2,
                "selected_occurrence_count": 1,
                "selected_repeat_count": 0,
                "selected_senders": ["u_alice_secret"],
                "unique_sender_count": 2,
                "extra_label": "https://secret.example.org/private?token=abc",
                "first_seen": None,
                "last_seen": None,
                "sample_evidence_ids": ["m-1"],
            }],
        }
        report = replace(base, member_focus=member_focus)
        opts = ExportOptions(redact=False, include_canonical_urls=False)

        preview = preview_export(report, format="json", options=opts)
        self.assertNotIn("raw_message_text", preview.excluded_data)
        self.assertIn("canonical_urls", preview.excluded_data)
        self.assertIn("unredacted_export_selected", preview.warnings)
        self.assertNotIn("canonical_urls_included", preview.warnings)

        payload = json.loads(export_report_json(report, opts))
        self.assertNotIn("raw_message_text", payload["export_metadata"]["excluded_data"])
        self.assertIn("canonical_urls", payload["export_metadata"]["excluded_data"])
        self.assertIn("unredacted_export_selected", payload["export_metadata"]["warnings"])
        for link in payload["duplicate_clusters"]["links"]:
            self.assertEqual(link["canonical_url"], "[链接]")
            self.assertEqual(link["host"], "[域名]")
        self.assertEqual(payload["member_focus"]["clusters"][0]["extra_label"], "[链接]")
        self.assertNotIn("secret.example.org/private", json.dumps(payload["duplicate_clusters"]))

    def test_write_report_export_restricts_posix_permissions(self):
        if os.name == "nt":
            self.skipTest("POSIX permissions check")
        report = self._compose_report()
        with tempfile.TemporaryDirectory() as tmp:
            out_path, _preview = write_report_export(report, Path(tmp), "report.json", format="json")
            mode = stat.S_IMODE(out_path.stat().st_mode)
            self.assertEqual(mode, 0o600)

    def test_png_preview_skips_rendering_by_default_and_renders_bounded_data_url_on_demand(self):
        report = self._compose_report()
        opts = ExportOptions(redact=True, theme_mode="dark", accent="cyan", title="Synthetic Poster")

        with mock.patch(
            "analytics.reporting.export.export_report_png",
            side_effect=AssertionError("preview_export must not render full PNG by default"),
        ):
            fast_preview = preview_export(report, format="png", options=opts)
        self.assertEqual(fast_preview.format, "png")
        self.assertIsNone(fast_preview.preview_data_url)
        self.assertGreaterEqual(fast_preview.estimated_bytes, 32_000)
        self.assertIsNone(fast_preview.to_dict()["preview_data_url"])

        rich_preview = preview_export(report, format="png", options=opts, include_png_preview=True)
        self.assertIsNotNone(rich_preview.preview_data_url)
        assert rich_preview.preview_data_url is not None
        self.assertTrue(rich_preview.preview_data_url.startswith("data:image/png;base64,"))
        raw_thumb = base64.b64decode(rich_preview.preview_data_url.split(",", 1)[1])
        with Image.open(io.BytesIO(raw_thumb)) as thumb_img:
            self.assertEqual(thumb_img.format, "PNG")
            self.assertLessEqual(thumb_img.width, 540)
            self.assertGreater(thumb_img.height, 0)
        full_png = export_report_png(report, opts)
        self.assertEqual(rich_preview.estimated_bytes, len(full_png))
        self.assertEqual(rich_preview.to_dict()["preview_data_url"], rich_preview.preview_data_url)

        html_preview = preview_export(report, format="html", options=opts, include_png_preview=True)
        self.assertIsNone(html_preview.preview_data_url)

if __name__ == "__main__":
    unittest.main()
