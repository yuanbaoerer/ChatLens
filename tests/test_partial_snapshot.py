"""Only a failed, freshly generated snapshot can be opened in explicitly partial mode."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from core import storage
from core.data import Archive
from core.diagnostics import write_report
from core.service import Service
from tests.test_core import fixture, SESSION


class PartialSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.service = Service(Path('ui'), self.root/'state')
        self.addCleanup(self.service.shutdown)
        self.previous = self.root/'previous'
        fixture(self.previous, count=4)
        self.service.import_archive(self.previous)
        self.lib = fixture(self.root/'snapshot', count=12)
        self.lib['account_dir'] = str(self.root/'account')
        self.bad = Path(self.lib['root'])/'message'/'message_1.db'

    def inspect(self):
        job = self.service._new_job('connect', 'synthetic')
        self.service._run(job, lambda: self.service._inspect_snapshot(job, self.lib, lambda: None))
        self.assertEqual(job['status'], 'failed')
        self.assertEqual(self.service.library['root'], str(self.previous))
        return job

    def test_confirmation_scope_and_rollback(self):
        self.bad.write_bytes(b'damaged')
        job = self.inspect()
        self.assertEqual(job.get('error_code'), 'partial_snapshot')
        self.assertTrue(self.service.state()['tasks'][0]['can_open_partial'])
        self.assertIn('message_1.db', job['detail'])
        with self.assertRaises(ValueError):
            self.service.open_partial('old')
        report = Path(write_report(self.service, self.root, job['id'])['path']).read_text(encoding='utf-8')
        self.assertNotIn('message_1.db', report)
        self.assertNotIn('account_dir', report)
        self.assertEqual(json.loads(report)['tasks'][0]['diagnostic']['unreadable_shards'], 1)
        state = self.service.call('open_partial', {'id': job['id']})
        self.assertEqual(state['library']['partial_shards'], 1)
        with closing(self.service.archive()) as archive:
            self.assertEqual(archive.message_count(SESSION, {}), 6)
        self.assertEqual(self.bad.read_bytes(), b'damaged')
        with self.assertRaises(ValueError):
            self.service.preview_incremental(folder=self.root)
        with self.assertRaises(ValueError):
            self.service.open_partial(job['id'])
        self.service.import_archive(self.previous)
        self.assertFalse(self.service.state()['library'].get('partial_shards'))

    def test_partial_export_is_labeled_and_is_not_an_incremental_base(self):
        self.bad.write_bytes(b'broken')
        job = self.inspect()
        self.service.open_partial(job['id'])
        self.service.config['export_dir'] = str(self.root/'output')
        with patch.object(self.service.pool, 'submit') as submit:
            self.service.call('export', {'sessions':[SESSION], 'format':'html', 'archiveZip':False})
        run, export, work = submit.call_args.args
        run(export, work)
        self.assertEqual(export['status'], 'completed', export['detail'])
        self.assertEqual(export['count'], 6)
        self.assertEqual(export['partial_shards'], 1)
        self.assertIn('部分记录', export['folder'])
        self.assertFalse(export['incremental'])
        self.assertIn('不完整',export['detail'])

    def test_incomplete_table_layout_and_other_shards_stay_strict(self):
        self.bad.unlink()
        with closing(sqlite3.connect(self.bad)) as db, db:
            db.execute('CREATE TABLE TimeStamp (id INTEGER)')
            db.execute('CREATE TABLE wcdb_builtin_compression_record (id INTEGER)')
        job = self.inspect()
        self.assertEqual(job['diagnostic']['schema_shards'], 1)
        self.bad.with_name('message_0.db').write_bytes(b'late failure')
        with self.assertRaises(ValueError):
            self.service.open_partial(job['id'])
        self.assertEqual(self.service.library['root'], str(self.previous))

    def test_all_damaged_cannot_be_opened(self):
        self.bad.write_bytes(b'')
        self.bad.with_name('message_0.db').write_bytes(b'')
        job = self.inspect()
        self.assertEqual(job.get('error_code'), 'no_readable_messages')
        self.assertFalse(self.service.state()['tasks'][0].get('can_open_partial'))
        with self.assertRaises(ValueError):
            self.service.open_partial(job['id'])

    def test_an_empty_table_in_the_only_surviving_shard_is_not_a_usable_chat(self):
        self.bad.write_bytes(b'corrupt')
        with closing(sqlite3.connect(self.bad.with_name('message_0.db'))) as db, db:
            table = db.execute("SELECT name FROM sqlite_master WHERE name LIKE 'Msg_%'").fetchone()[0]
            db.execute(f'DELETE FROM "{table}"')
        self.assertEqual(self.inspect()['error_code'], 'no_readable_messages')
        self.assertIsNone(self.service._pending_partial)

    def test_previous_failure_cannot_restore_after_sign_out(self):
        self.bad.write_bytes(b'corrupt')
        job = self.inspect()
        self.service.logout()
        with self.assertRaises(ValueError):
            self.service.open_partial(job['id'])
        self.assertIsNone(self.service.library)

    def test_delete_invalidates_button_and_failed_save_preserves_original(self):
        self.bad.write_bytes(b'broken')
        job = self.inspect()
        with patch.object(self.service, 'save', side_effect=OSError('write failed')), self.assertRaises(OSError):
            self.service.open_partial(job['id'])
        self.assertEqual(self.service.library['root'], str(self.previous))
        self.assertEqual(self.service.config['library']['root'], str(self.previous))
        self.assertTrue(self.service.state()['tasks'][0]['can_open_partial'])
        self.service.delete_tasks({'ids':[job['id']]})
        self.assertIsNone(self.service._pending_partial)
        with self.assertRaises(ValueError):
            self.service.open_partial(job['id'])

    def test_accepted_partial_view_remains_labeled_after_restart(self):
        self.bad.write_bytes(b'broken')
        job = self.inspect()
        self.service.open_partial(job['id'])
        self.service.shutdown()
        reopened = Service(Path('ui'), self.root/'state')
        self.addCleanup(reopened.shutdown)
        self.assertEqual(reopened.state()['library']['partial_shards'], 1)
        with reopened.read_archive() as archive:
            self.assertEqual(archive.message_count(SESSION, {}), 6)
        with self.assertRaises(ValueError):
            reopened.import_archive(self.lib['root'])
        self.assertFalse(any(t.get('can_open_partial') for t in reopened.state()['tasks']))

    def pending_snapshot(self):
        job = self.service._new_job('connect','synthetic')
        path = self.service.storage_root/'archives'/('a'*16)/('snapshot_'+job['id'][:12])
        library = fixture(path, count=6)
        (path/'message'/'message_1.db').write_bytes(b'bad')
        self.service._run(job, lambda: self.service._inspect_snapshot(job, library, lambda: None))
        self.assertEqual(job['error_code'], 'partial_snapshot')
        return job, path

    def test_migration_keeps_pending_snapshot_available_after_cleanup(self):
        job, _ = self.pending_snapshot()
        move = self.service._new_job('storage_migrate', 'synthetic')
        self.service._run(move, lambda: storage.migrate(self.service, self.root/'target', move))
        self.assertEqual(move['status'], 'completed', move['detail'])
        self.assertTrue(self.service.public_task(job).get('can_open_partial'))
        cleanup = self.service._new_job('storage_cleanup', 'synthetic cleanup')
        self.service._run(cleanup, lambda: storage.cleanup(self.service, cleanup))
        self.assertEqual(cleanup['status'], 'completed', cleanup['detail'])
        self.assertEqual(self.service.library['root'], str(self.previous))
        self.service.open_partial(job['id'])
        self.assertTrue(Path(self.service.library['root']).is_relative_to(self.service.storage_root))
        with self.service.read_archive() as archive:
            self.assertEqual(archive.message_count(SESSION, {}), 3)

    def test_migration_does_not_revalidate_a_changed_pending_snapshot(self):
        job, path = self.pending_snapshot()
        (path/'message'/'message_1.db').write_bytes(b'replaced')
        move = self.service._new_job('storage_migrate', 'synthetic')
        self.service._run(move, lambda: storage.migrate(self.service, self.root/'target', move))
        self.assertEqual(move['status'], 'completed', move['detail'])
        with self.assertRaisesRegex(ValueError, '变化'):
            self.service.open_partial(job['id'])
        self.assertEqual(self.service.library['root'], str(self.previous))

    def test_pending_snapshot_is_protected_until_a_retry(self):
        job, path = self.pending_snapshot()
        cleanup = self.service._new_job('storage_cleanup', 'synthetic cleanup')
        self.service._run(cleanup, lambda: storage.cleanup(self.service, cleanup))
        self.assertEqual(cleanup['status'], 'completed')
        self.assertTrue(path.exists())
        pending, self.service._pending_partial = self.service._pending_partial, None
        (path/'unrelated.txt').write_text('kept', encoding='utf-8')
        storage.discard_pending_snapshot(self.service, pending, lambda: None)
        self.assertTrue((path/'unrelated.txt').exists())
        (path/'unrelated.txt').unlink()
        storage.discard_pending_snapshot(self.service, (job['id'], {'root':str(self.previous)}), lambda: None)
        self.assertTrue(self.previous.exists())
        storage.discard_pending_snapshot(self.service, pending, lambda: None)
        self.assertFalse(path.exists())

    def test_good_snapshot_needs_no_approval(self):
        job = self.service._new_job('connect', 'synthetic')
        self.assertEqual(len(self.service._inspect_snapshot(job, self.lib, lambda: None)), 1)
        self.assertNotIn('excluded_shards', self.lib)
        with closing(Archive(self.lib)) as archive:
            self.assertEqual(archive.message_count(SESSION, {}), 12)
