import hashlib
import json
import socket
import sqlite3
import tempfile
import unittest
import urllib.request
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw

from analytics.adapters import ChatSourceAdapter, JsonlExportAdapter, SqliteArchiveAdapter
from analytics.analyzer import AnalysisContext, Cancellation, ProgressReporter
from analytics.analyzers.media_duplicates import MediaDuplicateAnalyzer
from analytics.models import MediaQuality, MediaRole, MediaStatus, TimeRange, TypeCoverage
from analytics.privacy import Pseudonymizer, resolve_safe_path
from analytics.snapshot import SnapshotBuilder
from tests.analytics.fixtures import ALICE, BOB, DIRECT, GROUP, STAMP, _table, export_fixture, sqlite_fixture, write_export


def instant(offset=0):
    return datetime.fromtimestamp(STAMP, timezone.utc) + timedelta(seconds=offset)


def source_files(root):
    return {
        path.relative_to(root): (path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
        for path in root.rglob("*") if path.is_file()
    }


class OfflineTestCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for module, name in (
            (urllib.request, "urlopen"), (urllib.request, "build_opener"),
            (socket, "create_connection"), (socket, "getaddrinfo"),
            (socket.socket, "connect"), (socket.socket, "connect_ex"), (socket.socket, "sendto"),
        ):
            blocked = self.enterContext(patch.object(module, name, side_effect=AssertionError("network disabled")))
            self.addCleanup(blocked.assert_not_called)

    def assert_no_sender_ids(self, snapshot):
        for output in (repr(snapshot), json.dumps(snapshot.to_dict())):
            for sender in (ALICE, BOB):
                self.assertNotIn(sender, output)

    def assert_pages_cover_snapshot(self, adapter):
        expected = adapter.build_snapshot(GROUP).messages
        first = adapter.page_messages(GROUP, limit=1)
        second = adapter.page_messages(GROUP, limit=1, after=first.next_cursor)
        self.assertEqual(first.messages[0].sent_at, second.messages[0].sent_at)
        seen = list(first.messages)
        page = second
        while True:
            seen.extend(page.messages)
            if page.next_cursor is None:
                break
            page = adapter.page_messages(GROUP, limit=2, after=page.next_cursor)
        self.assertEqual(seen, list(expected))
        with self.assertRaisesRegex(ValueError, "different snapshot"):
            adapter.page_messages(GROUP, TimeRange(instant(), instant(1)), after=first.next_cursor)


class JsonlAdapterTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.path, self.metadata, self.records = export_fixture(self.root / "export")
        self.adapter = JsonlExportAdapter(self.path)

    def test_repeat_and_reordered_import_keep_ids_coverage_and_evidence(self):
        first = self.adapter.build_snapshot(GROUP)
        second = JsonlExportAdapter(self.path).build_snapshot(GROUP)
        write_export(self.path, self.metadata, list(reversed(self.records)))
        reordered = self.adapter.build_snapshot(GROUP)
        self.assertEqual(first, second)
        self.assertEqual(reordered, first)
        self.assertRegex(first.snapshot_id, r"^[0-9a-f]{64}$")
        keys = [(message.sent_at, message.message_id) for message in first.messages]
        self.assertEqual(keys, sorted(set(keys)))
        self.assertEqual(first.coverage.total_top_level, 16)
        self.assertEqual(first.coverage.forward_child_count, 6)
        self.assertEqual(first.coverage.by_kind["chatrecord"], 2)
        self.assertEqual(first.coverage.earliest_at, instant())
        self.assertEqual(first.coverage.latest_at, instant(13))
        self.assertEqual(first.coverage.timezone, "Asia/Shanghai")
        parents = [msg for msg in first.messages if msg.kind == "chatrecord"]
        self.assertEqual({msg.text for msg in parents}, {"Thread", "Thread variant"})
        self.assertEqual(sum("message_id_collision:" in diag for diag in first.diagnostics), 1)
        for parent in parents:
            note, nested = parent.forward_children
            image, = nested.forward_children
            self.assertEqual(note.sent_at, instant(-30))
            self.assertEqual(note.text, "Earlier note")
            self.assertTrue(image.child_id.startswith(parent.message_id + "/"))
            webp, = image.media_refs
            self.assertTrue(webp.media_id.startswith(image.child_id + ":"))
            self.assertEqual((webp.mime, webp.frame_count, webp.dimensions), ("image/webp", 1, (16, 12)))
            self.assertFalse(parent.forward_truncated)
        fallback = next(msg for msg in first.messages if msg.text == "No server id")
        self.assertTrue(fallback.message_id.startswith("local:"))

    def test_media_status_and_original_coverage(self):
        snapshot = self.adapter.build_snapshot(GROUP)
        media_by_server = {msg.local_evidence.server_id: msg.media_refs for msg in snapshot.messages}
        png, = media_by_server["102"]
        self.assertEqual((png.status, png.mime), (MediaStatus.readable, "image/png"))
        self.assertEqual((png.role, png.quality), (MediaRole.main, MediaQuality.original))
        self.assertEqual((png.dimensions, png.frame_count, png.is_animated), ((16, 12), 1, False))
        self.assertEqual(png.content_hash, hashlib.sha256((self.path.parent / png.relative_path).read_bytes()).hexdigest())
        gif, = media_by_server["103"]
        self.assertEqual(gif.mime, "image/gif")
        self.assertEqual(gif.status, MediaStatus.readable)
        self.assertTrue(gif.is_animated)
        self.assertGreaterEqual(gif.frame_count, 2)
        thumbnail, main = media_by_server["106"]
        self.assertEqual((thumbnail.role, thumbnail.quality), (MediaRole.thumbnail, MediaQuality.thumbnail))
        self.assertEqual((thumbnail.status, main.status), (MediaStatus.readable, MediaStatus.missing))
        for server, status, reason in (
            ("107", MediaStatus.missing, "file_not_found"),
            ("108", MediaStatus.failed, "corrupt_image"),
            ("109", MediaStatus.failed, "path_outside_root"),
            ("110", MediaStatus.failed, "path_outside_root"),
            ("111", MediaStatus.unsupported, "aes_key_unavailable"),
            ("112", MediaStatus.unsupported, "invalid_silk_packets"),
            ("113", MediaStatus.not_requested, "skipped"),
        ):
            with self.subTest(server=server):
                ref, = media_by_server[server]
                self.assertEqual((ref.status, ref.reason), (status, reason))
                if reason == "path_outside_root":
                    self.assertIsNone(ref.relative_path)
                    self.assertIsNone(ref.content_hash)
        self.assertEqual(snapshot.coverage.media_by_kind["image"], TypeCoverage(
            eligible=8, readable=1, missing=2, unsupported=1, failed=3, not_requested=1,
        ))
        self.assertIn("resource_report_status:encrypted=1", snapshot.diagnostics)
        self.assertIn("resource_report_malformed:line=4", snapshot.diagnostics)
        self.assert_no_sender_ids(snapshot)

    def test_range_filters_before_media_reads_and_keeps_forward_context(self):
        window = TimeRange(instant(), instant(2))
        with patch.object(Image, "open", wraps=Image.open) as opening:
            snapshot = self.adapter.build_snapshot(GROUP, window)
        self.assertEqual({Path(call.args[0]).name for call in opening.call_args_list}, {"static.png", "animated.gif"})
        self.assertEqual({msg.local_evidence.server_id for msg in snapshot.messages}, {"101", "102", "103"})
        self.assertEqual({msg.local_evidence.server_id for msg in self.adapter.iter_messages(GROUP, window)},
                         {"101", "102", "103"})
        nested = self.adapter.build_snapshot(GROUP, TimeRange(instant(3), instant(4)))
        self.assertEqual((nested.coverage.total_top_level, nested.coverage.forward_child_count), (2, 6))

    def test_json_envelope_quote_link_and_immutable_maps(self):
        path = self.path.with_suffix(".json")
        write_export(path, self.metadata, self.records)
        adapter = JsonlExportAdapter(path, approved_root=self.root)
        self.assertIsInstance(adapter, ChatSourceAdapter)
        group, = adapter.list_groups()
        self.assertEqual((group.group_id, group.display_name), (GROUP, "Synthetic group"))
        snapshot = adapter.build_snapshot(GROUP)
        messages = {msg.kind: msg for msg in snapshot.messages if msg.kind in ("quote", "link")}
        original = next(msg for msg in snapshot.messages if msg.text == "Hello")
        quote = messages["quote"].reply_to
        self.assertEqual((quote.target_message_id, quote.sender_pseudonym, quote.text_excerpt),
                         (original.message_id, original.sender_pseudonym, "Hello"))
        self.assertEqual(messages["link"].link_meta.url, "https://example.invalid/article")
        self.assertEqual(messages["link"].link_meta.source_app, "Fixture app")
        with self.assertRaises(TypeError):
            snapshot.coverage.by_kind["quote"] = 3
        with self.assertRaises(TypeError):
            snapshot.coverage.media_by_kind["image"] = TypeCoverage()
        self.assertIsInstance(snapshot.messages, tuple)
        self.assert_no_sender_ids(snapshot)
        nested_png = next(msg for msg in snapshot.messages if msg.local_evidence.server_id == "102").media_refs[0]
        self.assertEqual(nested_png.relative_path, "export/synthetic_assets/resources/static.png")

    def test_depth_and_child_budget_mark_partial_trees(self):
        for bounds in ({"max_forward_depth": 1}, {"max_forward_children": 2}):
            with self.subTest(bounds=bounds):
                snapshot = JsonlExportAdapter(self.path, **bounds).build_snapshot(GROUP)
                self.assertEqual(snapshot.coverage.forward_child_count, 4)
                for parent in (msg for msg in snapshot.messages if msg.kind == "chatrecord"):
                    self.assertTrue(parent.forward_truncated)
                    self.assertTrue(parent.forward_children[1].truncated)

    def test_scope_isolates_identical_export_filenames(self):
        path, _, _ = export_fixture(self.root / "other")
        left = self.adapter.build_snapshot(GROUP).messages[0]
        right = JsonlExportAdapter(path).build_snapshot(GROUP).messages[0]
        self.assertNotEqual(left.source_id, right.source_id)
        self.assertNotEqual(left.sender_pseudonym, right.sender_pseudonym)
        self.assertNotEqual(left.message_id, right.message_id)

    def test_pages_include_same_second_ties_and_reject_stale_cursors(self):
        self.assert_pages_cover_snapshot(self.adapter)

    def test_thumbnail_without_status_or_report_preserves_missing_original(self):
        record = next(row for row in self.records if row["server_id"] == "106")
        del record["resource_status"]
        write_export(self.path, self.metadata, [record])
        snapshot = self.adapter.build_snapshot(GROUP)
        thumbnail, main = snapshot.messages[0].media_refs
        self.assertEqual((thumbnail.status, main.status), (MediaStatus.readable, MediaStatus.missing))
        self.assertEqual(snapshot.coverage.media_by_kind["image"], TypeCoverage(eligible=1, missing=1))

    def test_animation_over_decode_budget_is_reported_as_unreadable(self):
        with patch("analytics.adapters.jsonl_adapter.MAX_IMAGE_TOTAL_PIXELS", 200):
            snapshot = self.adapter.build_snapshot(GROUP)
        animation = next(msg for msg in snapshot.messages if msg.kind == "emoji")
        ref, = animation.media_refs
        self.assertEqual((ref.status, ref.reason), (MediaStatus.failed, "too_many_pixels"))
        self.assertIsNone(ref.content_hash)
        self.assertEqual(snapshot.coverage.media_by_kind["emoji"].failed, 1)

    def test_unreadable_optional_report_keeps_inline_media(self):
        original_open = Path.open

        def open_path(path, *args, **kwargs):
            if path.name == "resource-report.jsonl":
                raise PermissionError("synthetic locked report")
            return original_open(path, *args, **kwargs)

        with patch.object(Path, "open", open_path):
            snapshot = self.adapter.build_snapshot(GROUP)
        self.assertIn("resource_report_read_error", snapshot.diagnostics)
        self.assertEqual(snapshot.coverage.media_by_kind["image"].readable, 1)

    def test_reimport_resolved_media_keeps_one_message_and_its_identity(self):
        window = TimeRange(instant(5), instant(6))
        missing, = self.adapter.iter_messages(GROUP, window)
        asset = self.path.parent / "synthetic_assets/resources/missing.png"
        with Image.new("RGB", (2, 2)) as image:
            image.save(asset)
        readable, = self.adapter.iter_messages(GROUP, window)
        for copies in ((missing, readable), (readable, missing)):
            builder = SnapshotBuilder(source_id=missing.source_id, account_scope=missing.account_scope, group_id=GROUP)
            builder.add_messages(copies)
            snapshot = builder.build()
            only, = snapshot.messages
            self.assertEqual(only.message_id, missing.message_id)
            self.assertEqual(snapshot.coverage.media_by_kind["image"], TypeCoverage(eligible=1, readable=1))

    def test_ambiguous_quote_targets_are_cleared_at_all_depths(self):
        original, duplicate = self.records[:2]
        duplicate["text"] = "Other message with same server ID"
        parent = next(row for row in self.records if row["kind"] == "chatrecord")
        child = parent["forward"]["messages"][0]
        child.update(kind="quote", quote=original)
        write_export(self.path, self.metadata, self.records)
        snapshot = self.adapter.build_snapshot(GROUP)
        reply = next(msg for msg in snapshot.messages if msg.kind == "quote")
        forwarded = next(msg for msg in snapshot.messages if msg.kind == "chatrecord").forward_children[0]
        for item in (reply, forwarded):
            self.assertIsNone(item.reply_to.target_message_id)
            self.assertEqual(item.reply_to.text_excerpt, "Hello")

    def test_date_coverage_is_observed_per_kind(self):
        coverage = self.adapter.build_snapshot(GROUP).coverage
        self.assertEqual(coverage.dates_by_kind["text"].latest_at, instant(12))
        emoji = coverage.media_dates_by_kind["emoji"]
        self.assertEqual((emoji.earliest_at, emoji.latest_at), (instant(1), instant(1)))
        self.assertEqual(coverage.media_dates_by_kind["image"].latest_at, instant(11))
        self.assertNotIn("chatrecord", coverage.media_dates_by_kind)

    def test_unknown_timezone_and_invalid_timestamps_emit_diagnostics(self):
        meta = dict(self.metadata, time_zone="Mars/Olympus")
        records = [
            {
                "local_id": 1,
                "server_id": "bad-1",
                "shard": 0,
                "create_time": "not-a-timestamp",
                "kind": "text",
                "text": "Malformed create_time",
                "sender_wxid": "wxid_a",
                "sender": "Alice",
                "session": GROUP,
            },
            {
                "local_id": 2,
                "server_id": "bad-2",
                "shard": 0,
                "kind": "text",
                "text": "Missing timestamp",
                "sender_wxid": "wxid_a",
                "sender": "Alice",
                "session": GROUP,
            },
            {
                "local_id": 3,
                "server_id": "ok-3",
                "shard": 0,
                "create_time": 1_800_000_000,
                "kind": "chatrecord",
                "text": "Forward parent",
                "sender_wxid": "wxid_a",
                "sender": "Alice",
                "session": GROUP,
                "forward": {
                    "messages": [
                        {
                            "server_id": "child-bad-ts",
                            "create_time": "bad-child-ts",
                            "kind": "text",
                            "text": "Child with bad timestamp",
                            "sender_wxid": "wxid_b",
                            "sender": "Bob",
                        },
                        {
                            "server_id": "child-inherit-ts",
                            "kind": "text",
                            "text": "Child inheriting parent timestamp",
                            "sender_wxid": "wxid_b",
                            "sender": "Bob",
                        },
                    ]
                },
            },
        ]
        write_export(self.path, meta, records)
        snapshot = self.adapter.build_snapshot(GROUP)
        self.assertEqual(snapshot.coverage.timezone, "Asia/Shanghai")
        self.assertIn("unknown_timezone_fallback:Mars/Olympus", snapshot.diagnostics)
        self.assertIn("invalid_timestamp_fallback:count=3", snapshot.diagnostics)

        # Valid fixture has neither fallback diagnostic.
        clean_path, clean_meta, clean_records = export_fixture(self.root / "clean-export")
        clean_snapshot = JsonlExportAdapter(clean_path).build_snapshot(GROUP)
        self.assertFalse(any(d.startswith("unknown_timezone_fallback") for d in clean_snapshot.diagnostics))
        self.assertFalse(any(d.startswith("invalid_timestamp_fallback") for d in clean_snapshot.diagnostics))


class SqliteAdapterTests(OfflineTestCase):
    def test_shards_quotes_nested_forward_and_read_only(self):
        root = self.root / "db"
        library = sqlite_fixture(root)
        before = source_files(root)
        with SqliteArchiveAdapter(library) as adapter:
            group, = adapter.list_groups()
            self.assertIsNone(adapter.approved_root)
            self.assertEqual((group.group_id, group.message_count_hint), (GROUP, None))
            with self.assertRaises(KeyError):
                list(adapter.iter_messages(DIRECT))
            first = adapter.build_snapshot(GROUP)
            self.assertEqual(first, adapter.build_snapshot(GROUP))
            self.assertEqual((first.coverage.total_top_level, first.coverage.forward_child_count), (6, 3))
            self.assertEqual(first.coverage.by_kind, {"text": 3, "quote": 1, "chatrecord": 1, "image": 1})
            self.assertEqual(first.coverage.media_by_kind["image"], TypeCoverage(eligible=1, not_requested=1))
            self.assertEqual(first.messages[-1].text, "At the end")
            self.assertNotEqual(first.messages[-1].message_id, first.messages[-2].message_id)
            ties = list(adapter.iter_messages(GROUP, TimeRange(instant(), instant(1))))
            self.assertEqual([msg.local_evidence.shard for msg in ties], [0, 1])
            self.assertEqual([msg.text for msg in ties], ["Compressed hello", "Note:\nKeep this prefix"])
            subsecond = adapter.build_snapshot(GROUP, TimeRange(instant(0.1), instant(1.1)))
            reply, = subsecond.messages
            self.assertEqual(reply.reply_to.target_message_id, ties[0].message_id)
            self.assertEqual(reply.reply_to.sender_pseudonym, ties[0].sender_pseudonym)
            parent = next(msg for msg in first.messages if msg.kind == "chatrecord")
            note, nested = parent.forward_children
            self.assertEqual(note.sent_at, instant(-60))
            self.assertEqual(note.sender_pseudonym, ties[0].sender_pseudonym)
            self.assertEqual(note.reply_to.target_message_id, ties[0].message_id)
            self.assertEqual(note.reply_to.text_excerpt, "Compressed hello")
            sticker, = nested.forward_children
            self.assertEqual(sticker.kind, "emoji")
            image, = first.messages[-2].media_refs
            for ref in (image, *sticker.media_refs):
                self.assertEqual(ref.status, MediaStatus.not_requested)
                self.assertEqual(ref.reason, "offline_sqlite_without_media_store")
                self.assertIsNone(ref.content_hash)
            self.assert_no_sender_ids(first)
        self.assertEqual(before, source_files(root))

    def test_damaged_timestamp_is_skipped_and_diagnosed(self):
        library = sqlite_fixture(self.root / "db", damaged_timestamp=True)
        with SqliteArchiveAdapter(library) as adapter:
            snapshot = adapter.build_snapshot(GROUP)
            self.assertEqual(snapshot.coverage.total_top_level, 6)
            self.assertIn("sqlite_invalid_timestamp_rows:1", snapshot.diagnostics)
            self.assertNotIn("Unplaced message", repr(snapshot))

    def test_pages_include_cross_shard_ties(self):
        with SqliteArchiveAdapter(sqlite_fixture(self.root / "db")) as adapter:
            self.assert_pages_cover_snapshot(adapter)

    def test_list_groups_sorts_by_recent_activity_and_lists_members(self):
        root = self.root / "multi_group"
        library = sqlite_fixture(root)
        newer_group = "newer@chatroom"
        carol = "wxid_synthetic_carol"
        with closing(sqlite3.connect(root / "contact/contact.db")) as db, db:
            db.execute("INSERT INTO contact VALUES (5, ?, 0, '', '', 'Newer group', '', '', '')", (newer_group,))
            db.execute("INSERT INTO contact VALUES (6, ?, 0, '', '', 'Carol', '', '', '')", (carol,))
            db.execute("CREATE TABLE chat_room (id INTEGER, username TEXT)")
            db.execute("INSERT INTO chat_room VALUES (1, ?)", (GROUP,))
            db.execute("CREATE TABLE chatroom_member (room_id INTEGER, member_id INTEGER)")
            db.executemany("INSERT INTO chatroom_member VALUES (1, ?)", [(1,), (2,), (6,)])
        with closing(sqlite3.connect(root / "session/session.db")) as db, db:
            db.execute("INSERT INTO SessionTable VALUES (?, ?, ?, 'latest')", (newer_group, STAMP + 50, STAMP + 100))
        with closing(sqlite3.connect(root / "message/message_0.db")) as db, db:
            table = _table(newer_group)
            db.execute(f"""CREATE TABLE {table} (
                local_id INTEGER, server_id TEXT, local_type INTEGER, real_sender_id INTEGER,
                create_time INTEGER, message_content BLOB, compress_content BLOB)""")
            db.execute(f"INSERT INTO {table} VALUES (1, '301', 1, 1, ?, ?, NULL)", (STAMP + 50, f"{ALICE}:\nHi newer"))

        with SqliteArchiveAdapter(library) as adapter:
            groups = adapter.list_groups()
            self.assertEqual([item.group_id for item in groups], [newer_group, GROUP])
            self.assertEqual([item.last_active_at for item in groups], [STAMP + 100, STAMP + 4])

            members = adapter.list_group_members(GROUP)
            serialized = json.dumps(members, ensure_ascii=False)
            self.assertNotIn(ALICE, serialized)
            self.assertNotIn(BOB, serialized)
            self.assertNotIn(carol, serialized)
            by_name = {item["display_name"]: item for item in members}
            self.assertEqual(set(by_name), {"Alice", "Bob", "Carol"})
            self.assertEqual(by_name["Alice"]["message_count"], 3)
            self.assertEqual(by_name["Bob"]["message_count"], 3)
            self.assertEqual(by_name["Carol"]["message_count"], 0)
            self.assertIsNone(by_name["Carol"]["last_active_at"])

            snapshot = adapter.build_snapshot(GROUP)
            snapshot_senders = {msg.sender_pseudonym for msg in snapshot.messages}
            self.assertIn(by_name["Alice"]["sender_pseudonym"], snapshot_senders)
            self.assertIn(by_name["Bob"]["sender_pseudonym"], snapshot_senders)

            windowed = adapter.list_group_members(GROUP, TimeRange(instant(3), instant(10)))
            win_by_name = {item["display_name"]: item for item in windowed}
            self.assertEqual(win_by_name["Alice"]["message_count"], 2)
            self.assertEqual(win_by_name["Bob"]["message_count"], 0)

    def test_list_groups_does_not_scan_message_counts(self):
        library = sqlite_fixture(self.root / "db-noscan")
        adapter = SqliteArchiveAdapter(library)
        # Do not open the real archive: on Windows its SQLite handles would keep
        # the temporary fixture files locked during cleanup.
        def fail(*_args, **_kwargs):
            raise AssertionError("list_groups must not scan message counts")

        adapter._archive = SimpleNamespace(
            sessions=lambda: [{
                "username": GROUP,
                "is_group": 1,
                "display": "Group",
                "sort_time": STAMP,
            }],
            message_count=fail,
            close=lambda: None,
        )
        try:
            group, = adapter.list_groups()
            self.assertEqual(group.group_id, GROUP)
            self.assertIsNone(group.message_count_hint)
        finally:
            adapter.close()

    def test_approved_root_detection_precedence_and_symlink_safety(self):
        root = self.root / "detect_db"
        library = sqlite_fixture(root)
        explicit_dir = self.root / "explicit_media"
        media_key_dir = self.root / "library_media_root"
        assets_dir = self.root / "library_assets_root"
        auto_media = root / "media"
        auto_resources = root / "resources"
        auto_attach = root / "attach"
        for path in (explicit_dir, media_key_dir, assets_dir, auto_media, auto_resources, auto_attach):
            path.mkdir(parents=True)

        with SqliteArchiveAdapter(
            {**library, "media_root": str(media_key_dir), "assets_root": str(assets_dir)},
            media_root=explicit_dir,
        ) as adapter:
            self.assertEqual(adapter.approved_root, explicit_dir.resolve())

        with SqliteArchiveAdapter({**library, "media_root": str(media_key_dir), "assets_root": str(assets_dir)}) as adapter:
            self.assertEqual(adapter.approved_root, media_key_dir.resolve())

        with SqliteArchiveAdapter({**library, "assets_root": str(assets_dir)}) as adapter:
            self.assertEqual(adapter.approved_root, assets_dir.resolve())

        with SqliteArchiveAdapter(library) as adapter:
            self.assertEqual(adapter.approved_root, auto_media.resolve())

        auto_media.rmdir()
        with SqliteArchiveAdapter(library) as adapter:
            self.assertEqual(adapter.approved_root, auto_resources.resolve())

        auto_resources.rmdir()
        with SqliteArchiveAdapter(library) as adapter:
            self.assertEqual(adapter.approved_root, auto_attach.resolve())

        auto_attach.rmdir()
        outside_dir = self.root / "outside_media"
        outside_dir.mkdir()
        (root / "media").symlink_to(outside_dir)
        with SqliteArchiveAdapter(library) as adapter:
            self.assertIsNone(adapter.approved_root)

    def test_plain_media_resolution_and_duplicate_detection_end_to_end(self):
        root = self.root / "media_db"
        library = sqlite_fixture(root)
        media_dir = root / "media"
        (media_dir / "2026-01").mkdir(parents=True)
        (media_dir / "emoji").mkdir(parents=True)
        (media_dir / "thumbs").mkdir(parents=True)

        def make_sample_png(dest: Path, size=(64, 48)) -> bytes:
            img = Image.new("RGB", size, "white")
            draw = ImageDraw.Draw(img)
            draw.rectangle((size[0] // 8, size[1] // 8, size[0] - size[0] // 8, size[1] - size[1] // 8), fill="navy")
            draw.rectangle((size[0] // 4, size[1] // 4, size[0] // 2, size[1] // 2), fill="gold")
            img.save(dest, format="PNG")
            return dest.read_bytes()

        md5_exact_a = "11111111111111111111111111111111"
        md5_exact_b = "22222222222222222222222222222222"
        md5_near_c = "33333333333333333333333333333333"
        md5_gif_d = "44444444444444444444444444444444"
        md5_dat_e = "55555555555555555555555555555555"
        md5_missing_f = "66666666666666666666666666666666"
        md5_thumb_g = "77777777777777777777777777777777"
        md5_corrupt_h = "88888888888888888888888888888888"
        md5_escape_i = "99999999999999999999999999999999"
        md5_fwd_j = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

        png_bytes_a = make_sample_png(media_dir / "2026-01" / f"{md5_exact_a}.png", size=(64, 48))
        (media_dir / f"{md5_exact_b}.png").write_bytes(png_bytes_a)
        make_sample_png(media_dir / f"{md5_near_c}.png", size=(96, 72))

        frame1 = Image.new("RGB", (32, 32), "red")
        frame2 = Image.new("RGB", (32, 32), "blue")
        frame1.save(
            media_dir / "emoji" / f"{md5_gif_d}.gif",
            format="GIF",
            save_all=True,
            append_images=[frame2],
            duration=120,
            loop=0,
        )
        (media_dir / f"{md5_dat_e}.dat").write_bytes(b"\x07\x08V2\x08\x07encrypted-payload")
        make_sample_png(media_dir / f"{md5_thumb_g}_thumb.png", size=(16, 12))
        (media_dir / f"{md5_corrupt_h}.png").write_bytes(b"not-a-valid-png")
        outside_secret = self.root / "outside_secret.png"
        make_sample_png(outside_secret, size=(32, 32))
        (media_dir / f"{md5_escape_i}.png").symlink_to(outside_secret)
        escape_dir = self.root / "outside_dir"
        escape_dir.mkdir()
        make_sample_png(escape_dir / f"{md5_missing_f}.png", size=(32, 32))
        (media_dir / "linked_dir").symlink_to(escape_dir)
        make_sample_png(media_dir / f"{md5_fwd_j}.png", size=(40, 40))

        fwd_xml = f"""<msg><appmsg><type>19</type><title>MediaFwd</title><recorditem>
            <recordinfo><datalist>
                <dataitem datatype="2" dataid="{md5_fwd_j}"><fromusr>{BOB}</fromusr></dataitem>
            </datalist></recordinfo></recorditem></appmsg></msg>"""

        table = _table(GROUP)
        with closing(sqlite3.connect(root / "message/message_0.db")) as db, db:
            db.execute(f"DELETE FROM {table}")
            rows = [
                (10, "1001", 3, 1, STAMP + 10, f'{ALICE}:\n<msg><img md5="{md5_exact_a}" /></msg>', None),
                (11, "1002", 3, 2, STAMP + 11, f'{BOB}:\n<msg><img md5="{md5_exact_b}" /></msg>', None),
                (12, "1003", 3, 1, STAMP + 12, f'{ALICE}:\n<msg><img md5="{md5_near_c}" /></msg>', None),
                (13, "1004", 47, 2, STAMP + 13, f'{BOB}:\n<msg><emoji md5="{md5_gif_d}" /></msg>', None),
                (14, "1005", 3, 1, STAMP + 14, f'{ALICE}:\n<msg><img md5="{md5_dat_e}" /></msg>', None),
                (15, "1006", 3, 2, STAMP + 15, f'{BOB}:\n<msg><img md5="{md5_missing_f}" /></msg>', None),
                (16, "1007", 3, 1, STAMP + 16, f'{ALICE}:\n<msg><img/></msg>', None),
                (17, "1008", 3, 2, STAMP + 17, f'{BOB}:\n<msg><img md5="{md5_thumb_g}" /></msg>', None),
                (18, "1009", 3, 1, STAMP + 18, f'{ALICE}:\n<msg><img md5="{md5_corrupt_h}" /></msg>', None),
                (19, "1010", 3, 2, STAMP + 19, f'{BOB}:\n<msg><img md5="{md5_escape_i}" /></msg>', None),
                (20, "1011", 34, 1, STAMP + 20, f'{ALICE}:\n<msg><voicemsg voicelength="2000" /></msg>', None),
                (21, "1012", 49, 2, STAMP + 21, f'{BOB}:\n{fwd_xml}', None),
            ]
            db.executemany(f"INSERT INTO {table} VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        with closing(sqlite3.connect(root / "message/message_1.db")) as db, db:
            db.execute(f"DELETE FROM {table}")

        before_db = source_files(root)
        before_media = source_files(media_dir)

        with SqliteArchiveAdapter(library) as adapter:
            self.assertEqual(adapter.approved_root, media_dir.resolve())
            snapshot = adapter.build_snapshot(GROUP)
            by_srv = {msg.local_evidence.server_id: msg for msg in snapshot.messages}

            ref_a, = by_srv["1001"].media_refs
            self.assertEqual(ref_a.status, MediaStatus.readable)
            self.assertEqual(ref_a.role, MediaRole.main)
            self.assertEqual(ref_a.quality, MediaQuality.original)
            self.assertEqual(ref_a.relative_path, f"2026-01/{md5_exact_a}.png")
            self.assertEqual(ref_a.mime, "image/png")
            self.assertEqual(ref_a.dimensions, (64, 48))
            self.assertEqual(ref_a.frame_count, 1)
            self.assertFalse(ref_a.is_animated)
            self.assertEqual(ref_a.content_hash, hashlib.sha256(png_bytes_a).hexdigest())

            ref_gif, = by_srv["1004"].media_refs
            self.assertEqual(ref_gif.status, MediaStatus.readable)
            self.assertEqual(ref_gif.kind, "emoji")
            self.assertEqual(ref_gif.mime, "image/gif")
            self.assertEqual(ref_gif.dimensions, (32, 32))
            self.assertEqual(ref_gif.frame_count, 2)
            self.assertTrue(ref_gif.is_animated)

            ref_dat, = by_srv["1005"].media_refs
            self.assertEqual(ref_dat.status, MediaStatus.unsupported)
            self.assertEqual(ref_dat.reason, "encrypted_dat_requires_windows_decrypt")
            self.assertIsNone(ref_dat.relative_path)

            ref_missing, = by_srv["1006"].media_refs
            self.assertEqual(ref_missing.status, MediaStatus.missing)
            self.assertEqual(ref_missing.reason, "media_file_not_found")
            self.assertIsNone(ref_missing.relative_path)

            ref_noref, = by_srv["1007"].media_refs
            self.assertEqual(ref_noref.status, MediaStatus.not_requested)
            self.assertEqual(ref_noref.reason, "media_reference_unavailable")

            ref_thumb, = by_srv["1008"].media_refs
            self.assertEqual(ref_thumb.status, MediaStatus.readable)
            self.assertEqual(ref_thumb.role, MediaRole.thumbnail)
            self.assertEqual(ref_thumb.quality, MediaQuality.thumbnail)
            self.assertEqual(ref_thumb.relative_path, f"{md5_thumb_g}_thumb.png")

            ref_corrupt, = by_srv["1009"].media_refs
            self.assertEqual(ref_corrupt.status, MediaStatus.failed)
            self.assertEqual(ref_corrupt.reason, "corrupt_image")

            ref_escape, = by_srv["1010"].media_refs
            self.assertEqual(ref_escape.status, MediaStatus.missing)
            self.assertIsNone(ref_escape.relative_path)

            ref_voice, = by_srv["1011"].media_refs
            self.assertEqual(ref_voice.status, MediaStatus.not_requested)

            fwd_child, = by_srv["1012"].forward_children
            fwd_ref, = fwd_child.media_refs
            self.assertEqual(fwd_ref.status, MediaStatus.readable)
            self.assertEqual(fwd_ref.relative_path, f"{md5_fwd_j}.png")
            self.assertEqual(fwd_ref.dimensions, (40, 40))

            analyzer = MediaDuplicateAnalyzer()
            result = analyzer.run(
                snapshot,
                AnalysisContext(
                    workspace=self.root / "ws",
                    config={"media_root": str(adapter.approved_root)},
                ),
                Cancellation(),
                ProgressReporter(lambda _p, _m: None),
            )
            clusters = result.output["clusters"]
            exact_clusters = [c for c in clusters if c["relation"] == "exact_duplicate"]
            self.assertEqual(len(exact_clusters), 1)
            self.assertEqual(
                set(exact_clusters[0]["member_evidence_ids"]),
                {by_srv["1001"].message_id, by_srv["1002"].message_id},
            )
            near_candidates = [c for c in result.output["candidates"] if c["relation"] == "near_duplicate"]
            self.assertEqual(len(near_candidates), 1)
            pair_ids = {near_candidates[0]["left_evidence_id"], near_candidates[0]["right_evidence_id"]}
            self.assertEqual(pair_ids, {by_srv["1001"].message_id, by_srv["1003"].message_id})

        self.assertEqual(before_db, source_files(root))
        self.assertEqual(before_media, source_files(media_dir))

    def test_packed_info_data_and_bounded_media_index(self):
        root = self.root / "packed_db"
        library = sqlite_fixture(root)
        media_dir = self.root / "external_media"
        media_dir.mkdir()

        digest_hex = "fedcba9876543210fedcba9876543210"
        packed_blob = b"\x12\x10" + bytes.fromhex(digest_hex)
        img = Image.new("RGB", (24, 24), "green")
        img.save(media_dir / f"{digest_hex}.png", format="PNG")
        (media_dir / "zzzz_extra1.png").write_bytes((media_dir / f"{digest_hex}.png").read_bytes())
        (media_dir / "zzzz_extra2.png").write_bytes((media_dir / f"{digest_hex}.png").read_bytes())

        table = _table(GROUP)
        with closing(sqlite3.connect(root / "message/message_0.db")) as db, db:
            db.execute(f"DELETE FROM {table}")
            db.execute(f"ALTER TABLE {table} ADD COLUMN packed_info_data BLOB")
            db.execute(
                f"INSERT INTO {table} (local_id, server_id, local_type, real_sender_id, create_time, message_content, compress_content, packed_info_data) VALUES (?, ?, ?, ?, ?, ?, NULL, ?)",
                (1, "2001", 3, 1, STAMP + 30, f"{ALICE}:\n<msg><img/></msg>", packed_blob),
            )
        with closing(sqlite3.connect(root / "message/message_1.db")) as db, db:
            db.execute(f"DELETE FROM {table}")

        with SqliteArchiveAdapter(library, media_root=media_dir, max_indexed_files=2) as adapter:
            snapshot = adapter.build_snapshot(GROUP)
            msg, = snapshot.messages
            ref, = msg.media_refs
            self.assertEqual(ref.status, MediaStatus.readable)
            self.assertEqual(ref.relative_path, f"{digest_hex}.png")
            self.assertIn("sqlite_media_index_truncated:2", snapshot.diagnostics)


class PrivacyAndTimeTests(OfflineTestCase):
    def test_resolves_paths_only_inside_approved_root(self):
        approved = self.root / "approved"
        approved.mkdir()
        (approved / "image..png").touch()
        (approved / "local.png").symlink_to("image..png")
        (approved / "outside.png").symlink_to(self.root / "outside.png")
        self.assertEqual(
            resolve_safe_path(approved, "local.png"),
            (approved / "image..png").resolve(),
        )
        for invalid in ("../outside.png", "outside.png", r"C:\sample.png", r"C:sample.png", "/sample.png"):
            with self.subTest(invalid=invalid):
                self.assertIsNone(resolve_safe_path(approved, invalid))

    def test_pseudonyms_are_stable_within_scopes(self):
        a = Pseudonymizer("synthetic-scope-a")
        b = Pseudonymizer("synthetic-scope-b")
        self.assertEqual(a(ALICE, display_name="Alice"), a(ALICE, display_name="Renamed"))
        self.assertEqual(a(display_name="Alice"), Pseudonymizer("synthetic-scope-a")(display_name="Alice"))
        self.assertNotEqual(a(ALICE), b(ALICE))
        self.assertNotIn(ALICE, a(ALICE))

    def test_time_range_rejects_naive_equal_and_inverted_bounds(self):
        for start, end in ((datetime(2026, 1, 1), None), (instant(), instant()), (instant(1), instant())):
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                TimeRange(start, end)
        window = TimeRange(instant(), instant(1))
        self.assertTrue(window.contains(instant().astimezone(timezone(timedelta(hours=8)))))
        self.assertFalse(window.contains(instant(1)))
