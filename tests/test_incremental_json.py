"""Round-trip JSON and JSONL through the same service actions as the task page."""
import hashlib
import json
import os
import re
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from tests import test_incremental as single, test_incremental_batch as batch
from tests.test_core import SESSION
from tests.test_game_emojis import game_xml


class JsonIncrementalTests(unittest.TestCase):
    setUp = batch.IncrementalBatchTests.setUp
    run_job = single.IncrementalExportTests.run_job
    export = single.IncrementalExportTests.export
    preview = single.IncrementalExportTests.preview
    start = single.IncrementalExportTests.start
    rejected = single.IncrementalExportTests.rejected

    def read(self, path):
        with path.open(encoding='utf-8') as stream:
            if path.suffix == '.json':
                data = json.load(stream)
                self.assertEqual(data['count'], len(data['messages']))
                return data['metadata'], data['messages']
            self.assertEqual(path.suffix, '.jsonl')
            return json.loads(next(stream))['metadata'], [json.loads(line) for line in stream]

    def check_link(self, index, path, count):
        link = quote(path.relative_to(index.parent).as_posix())
        self.assertRegex(index.read_text('utf-8'),
                         rf'href="{re.escape(link)}"[^>]*>[^<]*</a>\s*<span>{count} 条 · {path.suffix[1:].upper()}')

    def update(self, preview, direction='both'):
        task = self.run_job('start_incremental', {'token': preview['token'], 'direction': direction})
        self.assertEqual(task['status'], 'completed', task['detail'])
        self.assertTrue(task['incremental'])
        self.assertEqual(task['progress'], 100)
        return task

    def test_range_both_sides_keeps_old_records_and_all_media_paths(self):
        table = 'Msg_' + hashlib.md5(SESSION.encode()).hexdigest()
        source = Path(self.service.library['root'])/'message/message_0.db'
        with closing(sqlite3.connect(source)) as db, db:
            db.executemany(f'UPDATE {table} SET local_type=47,message_content=? WHERE local_id=?',
                           [(game_xml('dice', value), number) for value, number in enumerate((11, 13, 16), 1)])
            # A later copy of the same server message must not be emitted twice.
            db.execute(f'INSERT INTO {table} VALUES (18,?,47,18,2,?,?,NULL,NULL)',
                       ('13', batch.BASE + 61, game_xml('dice', 2)))
            db.execute(f'UPDATE {table} SET message_content=? WHERE local_id=15',
                       ('换行\n转义 "}, \\"messages\\":[ \u2028 🍀',))
        for fmt in ('json', 'jsonl'):
            with self.subTest(fmt=fmt):
                job = self.export(format=fmt, start=batch.MINUTE, end=batch.MINUTE, includeAvatars=False)
                self.assertTrue(job['incremental'])
                path = self.service.task_file(job['id'])
                self.assertEqual(path.suffix, '.' + fmt)
                meta, original = self.read(path)
                self.assertEqual([int(m['server_id']) for m in original], [13, 14, 15])
                preview = self.preview(job)
                self.assertEqual((preview['before'], preview['after']), (2, 2))
                middle = self.update(preview, 'before')
                self.assertEqual([int(m['server_id']) for m in self.read(path)[1]], list(range(11, 16)))
                preview = self.preview(middle)
                self.assertEqual((preview['before'], preview['after']), (0, 2))
                final = self.update(preview, 'after')
                self.assertEqual(self.service.task_file(final['id']), path)
                self.assertEqual((final['format'], final['count'], final['added']), (fmt, 7, 2))
                self.assertEqual((final['start_time'], final['end_time']), (batch.BASE - 2, batch.BASE + 60))
                current, rows = self.read(path)
                self.assertEqual(current['export_options'], meta['export_options'])
                self.assertEqual([int(m['server_id']) for m in rows], list(range(11, 18)))
                self.assertEqual(rows[2:5], original)
                for row in (rows[0], rows[2], rows[5]):
                    asset = Path(row['resources'][0]['path'])
                    self.assertFalse(asset.is_absolute())
                    self.assertTrue((path.parent/asset).resolve().is_relative_to(path.parent))
                    self.assertTrue((path.parent/asset).read_bytes().startswith(b'\x89PNG'))
                self.check_link(path.parent/'index.html', path, 7)
                self.assertEqual(self.preview(final)['choices'], [])

    def test_moved_batch_is_transactional_and_only_updates_changed_children(self):
        for fmt in ('json', 'jsonl'):
            with self.subTest(fmt=fmt):
                job = self.export(format=fmt, sessions=list(batch.ROWS), start=batch.MINUTE, end=batch.MINUTE)
                root = self.root/('移动 #50% ' + fmt)
                self.service.task_folder(job['id']).rename(root)
                index = root/'index.html'
                children = {self.read(p)[0]['session']: p for p in root.glob(f'*/*.{fmt}')}
                self.assertEqual(set(children), set(batch.ROWS))
                quiet = children['unchanged'].parent
                original = single.files(root)
                untouched = single.files(quiet)
                preview = self.service.preview_incremental(folder=root)
                self.assertEqual((preview['batch'], preview['changed'], preview['added']), (3, 2, 5))
                replace = os.replace

                def fail_directory(source, target):
                    if Path(target).resolve() == index:
                        raise OSError('synthetic directory write error')
                    return replace(source, target)

                with patch('os.replace', fail_directory), patch('os.link', side_effect=OSError('no hard links')):
                    failed = self.run_job('start_incremental', {'token': preview['token']})
                self.assertEqual(failed['status'], 'failed')
                self.assertEqual(single.files(root), original)
                updated = self.update(self.service.preview_incremental(folder=root))
                self.assertEqual(self.service.task_file(updated['id']), index)
                self.assertEqual((updated['format'], updated['count'], updated['session_exported']), (fmt, 10, 2))
                self.assertEqual(single.files(quiet), untouched)
                self.assertEqual(updated['size_info']['bytes'], sum(map(len, single.files(root).values())))
                for name, path in children.items():
                    ids = [i for i, _, _ in batch.ROWS[name]]
                    self.assertEqual([int(m['server_id']) for m in self.read(path)[1]], ids)
                    self.check_link(index, path, len(ids))
                self.assertEqual(self.preview(updated)['added'], 0)

    def test_wrong_account_and_same_size_edit_after_preview_are_rejected(self):
        for fmt in ('json', 'jsonl'):
            with self.subTest(fmt=fmt):
                job = self.export(format=fmt, start=batch.MINUTE, end=batch.MINUTE)
                with patch.dict(self.service.library, wxid='other'), self.assertRaises(ValueError):
                    self.preview(job)
                path = self.service.task_file(job['id'])
                preview = self.preview(job)
                stamp = path.stat()
                edited = path.read_bytes().replace('合成消息 13'.encode(), '合成消息 99'.encode(), 1)
                self.assertNotEqual(edited, path.read_bytes())
                path.write_bytes(edited)
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                original = single.files(path.parent)
                self.rejected(preview)
                with self.assertRaises(ValueError):
                    self.preview(job)
                self.assertEqual(single.files(path.parent), original)

    def test_zip_and_filtered_exports_stay_ineligible(self):
        for fmt in ('json', 'jsonl'):
            for options in ({'archiveZip': True}, {'query': '合成'}, {'kind': 'image'}):
                with self.subTest(fmt=fmt, options=options):
                    job = self.export(format=fmt, **options)
                    self.assertFalse(job.get('incremental'))
                    with self.assertRaises(ValueError):
                        self.preview(job)

    def test_empty_range_and_cancel_before_publish(self):
        for fmt in ('json', 'jsonl'):
            with self.subTest(fmt=fmt):
                job = self.export(format=fmt, start='2026-01-16T11:00', end='2026-01-16T11:01')
                path = self.service.task_file(job['id'])
                self.assertEqual(self.read(path)[1], [])
                prior = single.files(path.parent)
                preview = self.preview(job)
                self.assertEqual((preview['before'], preview['after']), (0, 7))
                cancelled = self.start(preview, cancel=True)
                self.assertEqual(cancelled['status'], 'cancelled')
                self.assertEqual(single.files(path.parent), prior)
                updated = self.update(self.preview(job))
                self.assertEqual(updated['count'], 7)
                self.assertEqual(len(self.read(path)[1]), 7)

    def test_failed_restore_preserves_a_recoverable_copy(self):
        job = self.export(format='jsonl', start=batch.MINUTE, end=batch.MINUTE)
        path = self.service.task_file(job['id'])
        original = path.read_bytes()
        preview = self.preview(job)
        replace = os.replace

        def busy(source, target):
            if Path(target) == path.parent/'index.html' or Path(source).name == '.moect-previous.jsonl':
                raise PermissionError('busy')
            return replace(source, target)

        with patch('os.replace', busy):
            failed = self.start(preview)
        self.assertEqual(failed['status'], 'failed')
        backup, = path.parent.rglob('.moect-previous.jsonl')
        self.assertIn(backup.name, failed['detail'])
        self.assertEqual(backup.read_bytes(), original)

    def test_missing_assets_and_invalid_directory_state_do_not_change_the_document(self):
        from core import incremental_json
        for fmt in ('json', 'jsonl'):
            with self.subTest(fmt=fmt):
                job = self.export(format=fmt, start=batch.MINUTE, end=batch.MINUTE)
                path = self.service.task_file(job['id'])
                original = path.read_bytes()
                index = path.parent/'index.html'
                raw = index.read_bytes()
                for state in (None, {}, {'digest': hashlib.sha256(original).hexdigest()}):
                    index.write_bytes(incremental_json.seal(raw.split(incremental_json.MARK)[0], [state]))
                    with self.assertRaises(ValueError):
                        self.preview(job)
                index.write_bytes(raw)
                (path.parent/(path.stem + '_assets')).rename(path.parent/'renamed')
                with self.assertRaises(ValueError):
                    self.preview(job)
                self.assertEqual(path.read_bytes(), original)

    def test_new_snapshot_same_second_appends_without_rendering_history(self):
        jobs = [self.export(format=fmt) for fmt in ('json', 'jsonl')]
        source = Path(self.service.library['root'])/'message/message_1.db'
        table = 'Msg_' + hashlib.md5(SESSION.encode()).hexdigest()
        with closing(sqlite3.connect(source)) as db, db:
            db.executemany(f'INSERT INTO {table} VALUES (?,?,1,?,2,?,?,NULL,NULL)',
                           [(i, str(server), i, batch.BASE + 60, f'合成消息 {server}')
                            for i, server in ((18, 17), (19, 19))])
        for job in jobs:
            with self.subTest(fmt=job['format']):
                path = self.service.task_file(job['id'])
                original = self.read(path)[1]
                with patch('core.incremental_json.iter_records', side_effect=AssertionError('reparsed history')):
                    preview = self.preview(job)
                    self.assertEqual((preview['before'], preview['after']), (0, 1))
                    updated = self.update(preview)
                rows = self.read(path)[1]
                self.assertEqual(rows[:-1], original)
                self.assertEqual(rows[-1]['server_id'], '19')
                self.assertEqual(self.preview(updated)['choices'], [])

    def test_append_then_backfill_preserves_order(self):
        for fmt in ('json', 'jsonl'):
            with self.subTest(fmt=fmt):
                job = self.export(format=fmt, start=batch.MINUTE, end=batch.MINUTE)
                later = self.update(self.preview(job), 'after')
                preview = self.preview(later)
                self.assertEqual((preview['before'], preview['after']), (2, 0))
                final = self.update(preview, 'before')
                rows = self.read(self.service.task_file(final['id']))[1]
                self.assertEqual([int(m['server_id']) for m in rows], list(range(11, 18)))
                self.assertEqual(self.preview(final)['added'], 0)

    def test_legacy_directory_is_verified_before_adoption(self):
        from core import incremental
        source = Path(self.service.library['root'])/'message/message_0.db'
        table = 'Msg_' + hashlib.md5(SESSION.encode()).hexdigest()
        with closing(sqlite3.connect(source)) as db, db:
            db.execute(f'UPDATE {table} SET real_sender_id=1 WHERE local_id=13')
        for fmt in ('json', 'jsonl'):
            with self.subTest(fmt=fmt):
                # Generate the former export layout, without the new directory checkpoint.
                with patch.object(incremental, 'eligible', return_value=False):
                    job = self.export(format=fmt, start=batch.MINUTE, end=batch.MINUTE)
                path = self.service.task_file(job['id'])
                saved = path.read_bytes()
                path.write_bytes(saved.replace('合成消息 13'.encode(), '篡改消息 13'.encode()))
                with self.assertRaises(ValueError):
                    self.service.preview_incremental(folder=path.parent)
                path.write_bytes(saved)
                preview = self.service.preview_incremental(folder=path.parent)
                self.assertTrue(preview['legacy'])
                updated = self.update(preview)
                self.assertEqual(updated['count'], 7)
                self.assertFalse(self.preview(updated)['legacy'])
                self.assertEqual(self.preview(updated)['choices'], [])


class JsonAttachmentTests(unittest.TestCase):
    setUp = single.IncrementalExportTests.setUp
    run_job = single.IncrementalExportTests.run_job
    export = single.IncrementalExportTests.export
    preview = single.IncrementalExportTests.preview
    read = JsonIncrementalTests.read
    update = JsonIncrementalTests.update

    def test_repair_without_new_messages_preserves_original_media(self):
        from tests.test_resources import PNG
        images = Path(self.library['account_dir'])/'msg/attach'/self.table[4:]/'2026-10/Img'
        photo = images/('c'*32 + '_h.png')
        for fmt in ('json', 'jsonl'):
            with self.subTest(fmt=fmt):
                photo.unlink(missing_ok=True)
                job = self.export(format=fmt)
                path = self.service.task_file(job['id'])
                existing = single.files(path.parent)
                photo.write_bytes(PNG)
                preview = self.preview(job)
                self.assertEqual((preview['added'], preview['repaired']), (0, 1))
                updated = self.update(preview)
                self.assertEqual((updated['count'], updated['repaired']), (job['count'], 1))
                row = next(r for r in self.read(path)[1] if r['server_id'] == '15')
                self.assertNotIn('resource_status', row)
                self.assertEqual((path.parent/row['resources'][0]['path']).read_bytes(), PNG)
                for name, content in existing.items():
                    if name not in (Path(path.name), Path('index.html')):
                        self.assertEqual((path.parent/name).read_bytes(), content)
                self.assertEqual(self.preview(updated)['choices'], [])
