"""MCP indexes share the desktop's cache lifecycle. All data here is synthetic."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import storage
from core.service import Service

PROJECT = Path(__file__).resolve().parents[1]


class McpStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()/'state'
        self.service = Service(PROJECT/'ui', self.root, desktop=True)
        self.addCleanup(self.service.shutdown)
        self.service.config['export_dir'] = str(self.root.parent/'exports')

    def group(self, key, age=100):
        folder = self.root/'mcp-cache'/(key * 24)
        folder.mkdir(parents=True)
        for suffix, data in [('', b'index'), ('-journal', b'log')]:
            path = folder/('history.sqlite' + suffix)
            path.write_bytes(data)
            os.utime(path, (age, age))
        os.utime(folder, (age, age))
        return folder

    def run_job(self, directory=None, status='completed'):
        with patch.object(self.service.pool, 'submit') as submit:
            self.service.storage_job('storage_migrate' if directory else 'storage_cleanup', directory)
        run, job, work = submit.call_args.args
        run(job, work)
        self.assertEqual(job['status'], status, job['detail'])
        self.assertFalse(self.service._maintenance)
        return job

    def test_manual_cleanup_preserves_snapshot_legacy_exports_and_unrecognized_folders(self):
        removable = self.group('a')
        protected = self.group('b')
        unknown = self.group('x')
        self.service.config['export_dir'] = str(protected/'export')
        (protected/'export').mkdir()
        exported = protected/'export'/'archive.html'
        exported.write_bytes(b'export')
        live = self.root/'archives'/'account'/'snapshot_000000000001'
        live.mkdir(parents=True)
        (live/'active.db').write_bytes(b'data')
        self.service.library = self.service.config['library'] = {'root': str(live)}
        with self.assertRaises(ValueError):
            self.service.set_export_directory(removable/'exports')
        before = self.service.get_storage_info()
        self.assertEqual(before['roots'][0]['categories']['mcp-cache'], 24)
        self.assertEqual(self.run_job()['freed_bytes'], 8)
        self.assertEqual(self.service.get_storage_info()['bytes'], before['bytes'] - 8)
        self.assertFalse(removable.exists())
        for path in (exported, protected/'history.sqlite', unknown/'history.sqlite', live/'active.db'):
            self.assertTrue(path.is_file(), str(path))

    def test_quota_evicts_whole_groups_oldest_first(self):
        old = self.group('a', 10)
        recent = self.group('b', 20)
        total = self.service.get_storage_info()['bytes']
        job = self.service._new_job('storage_cleanup', 'Synthetic')
        storage.cleanup(self.service, job, limit_bytes=total - 1)
        self.assertEqual(job['freed_bytes'], 8)
        self.assertFalse(old.exists())
        self.assertEqual((recent/'history.sqlite').read_bytes(), b'index')
        self.assertEqual((recent/'history.sqlite-journal').read_bytes(), b'log')

    def test_migration_relocates_indexes_but_not_lock_then_cleans_new_root(self):
        original = self.group('c')
        self.run_job(self.root.parent/'target')
        self.assertFalse(original.exists())
        self.assertTrue((self.root/'.mcp-cache.lock').exists())
        self.assertFalse((self.service.storage_root/'.mcp-cache.lock').exists())
        moved = self.service.storage_root/original.relative_to(self.root)
        self.assertEqual((moved/'history.sqlite').read_bytes(), b'index')
        self.assertEqual((moved/'history.sqlite-journal').read_bytes(), b'log')
        self.assertEqual(self.service.get_storage_info()['bytes'], 8)
        self.assertEqual(self.run_job()['freed_bytes'], 8)
        self.assertFalse(moved.exists())

    def test_nested_location_is_counted_and_cleaned_after_reset(self):
        self.group('a')
        self.run_job(self.root.parent/'external')
        self.run_job(self.root)
        old = self.service.storage_root
        self.assertEqual(old.parent, self.root)
        self.service.reset_storage()
        self.assertEqual(self.service.get_storage_info()['bytes'], 8)
        self.assertEqual(self.run_job()['freed_bytes'], 8)
        self.assertFalse(old.exists())
        self.assertTrue((self.root/'config.json').exists())
        self.assertEqual(self.service.config['storage_history'], [])

    def test_mcp_process_excludes_destructive_maintenance_and_defers_quota(self):
        group = self.group('a')
        code = """
import sys
from core import storage
with storage.mcp_lock(sys.argv[1]):
    print('locked', flush=True)
    sys.stdin.readline()
"""
        with subprocess.Popen([sys.executable, '-B', '-c', code, str(self.root)], cwd=PROJECT,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
            try:
                self.assertEqual(child.stdout.readline().strip(), 'locked')
                with self.assertRaises(BlockingIOError):
                    self.service.reset_storage()
                for target in (None, self.root.parent/'target'):
                    self.assertIn('MCP', self.run_job(target, 'failed')['detail'])
                self.service._startup_storage_limit = self.service.config['storage_limit_gb'] = 1
                self.service._maintenance = True
                with patch.object(self.service, '_schedule_storage_check') as schedule:
                    self.service._check_storage_limit()
                schedule.assert_called_once_with(5)
                self.assertFalse(self.service._maintenance)
                self.assertTrue(group.is_dir())
            finally:
                child.communicate('\n', timeout=10)
        self.assertEqual(child.returncode, 0)
        self.assertEqual(self.run_job()['freed_bytes'], 8)
        self.assertFalse(group.exists())


if __name__ == '__main__':
    unittest.main()
