"""Separate desktop writers, preserve unreadable settings, and keep read-only access."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.service import Service

ROOT = Path(__file__).resolve().parents[1]


class ConfigSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root/'config.json'

    def open(self, desktop=True):
        service = Service(ROOT/'ui', self.root, desktop=desktop)
        self.addCleanup(service.shutdown)
        return service

    def test_obsolete_recovery_tasks_are_history_only(self):
        saved = {'image_recovery_skip_help':True, 'tasks':[
            dict(id='old', kind='recover_images', status='running', title='旧版任务'),
            dict(id='failed', kind='recover_images', status='failed', title='旧版失败',
                 detail='请在本条任务中点「匹配本地原图」', can_match_photos=True),
            dict(id='kept', kind='export', status='completed', title='旧版导出')]}
        self.path.write_text(json.dumps(saved), encoding='utf-8')
        service = self.open()
        with self.assertRaisesRegex(ValueError, '不支持的操作'):
            service.call('recover_images', {})
        state = service.state()
        self.assertNotIn('image_recovery_skip_help', state)
        self.assertEqual({t['id']:t['status'] for t in state['tasks']},
                         {'old':'interrupted', 'failed':'failed', 'kept':'completed'})
        for task in state['tasks']:
            self.assertNotIn('can_match_photos', task)
            self.assertNotIn('匹配本地原图', task.get('detail', ''))
        service.shutdown()
        self.assertNotIn('image_recovery_skip_help', json.loads(self.path.read_text(encoding='utf-8')))

    def test_one_damaged_task_row_does_not_break_session_sorting(self):
        from core.service import session_scope
        lib = dict(root=str(self.root/'snapshot'), wxid='synthetic')
        scope = session_scope(lib)
        rows = [dict(session=uid, status='completed', count=n)
                for uid, n in [('friend',5),('bad',None),(123,3),('bad',-1)]]
        task = dict(id='old', kind='export', status='completed', session_scope=scope, session_progress=rows)
        self.path.write_text(json.dumps(dict(library=lib, tasks=[task])), encoding='utf-8')
        stats = self.open().session_stats(scope)
        self.assertEqual(list(stats), ['friend:friend'])
        self.assertEqual(stats['friend:friend']['exportedMessageCount'], 5)

    def test_noop_settings_and_empty_history_do_not_write_or_discard_preferences(self):
        service = self.open()
        service.settings({'theme':'dark', 'storage_limit_gb':5})
        with patch.object(service, 'save', side_effect=OSError('disk full')) as save:
            service.settings({'theme':'dark', 'storage_limit_gb':5})
            self.assertEqual(service.delete_tasks({'clear':True})['deleted'], 0)
            save.assert_not_called()
            with self.assertRaises(OSError):
                service.settings({'theme':'light', 'storage_limit_gb':1, 'favorites_help_hidden':True})
        self.assertEqual((service.config['theme'],service.config['storage_limit_gb']), ('dark',5))
        self.assertFalse(service.config['favorites_help_hidden'])

    def test_second_desktop_process_blocked_until_shutdown(self):
        first = self.open()
        first.settings({'theme': 'dark'})
        # Use a new interpreter, not a fork that might inherit a lock.
        code = """import sys
from pathlib import Path
from core.service import Service
try:
    svc = Service(Path('ui'), sys.argv[1], desktop=True)
except OSError as exc:
    if 'Moect' not in str(exc):
        raise
    sys.exit(23)
assert svc.config['theme'] == 'dark'
svc.shutdown()
"""
        def launch():
            return subprocess.run([sys.executable, '-B', '-c', code, str(self.root)],
                                  cwd=ROOT, capture_output=True, timeout=30)
        before = self.path.read_bytes()
        blocked = launch()
        self.assertEqual(blocked.returncode, 23, blocked.stderr)
        self.assertEqual(self.path.read_bytes(), before)
        # Other profiles remain independent.
        other = Service(ROOT/'ui', self.root/'separate', desktop=True)
        other.shutdown()
        first.shutdown()
        restarted = launch()
        self.assertEqual(restarted.returncode, 0, restarted.stderr)

    def test_read_only_mcp_can_read_while_desktop_is_open(self):
        from mcp_server import open_snapshot
        from tests.test_core import fixture, SESSION
        service = self.open()
        service.config['library'] = fixture(self.root/'fixture', count=4)
        service.save()
        with open_snapshot(self.path) as (_, archive):
            self.assertEqual(archive.message_count(SESSION, {}), 4)

    def test_stale_non_desktop_service_cannot_undo_new_tasks_or_logout(self):
        first = self.open(False)
        first.config['library'] = {'root': str(self.root/'backup')}
        first.save()
        stale = self.open(False)
        first.config['tasks'] = [dict(kind='export', status='completed', id='kept')]
        first.config['theme'] = 'dark'
        first.logout()
        first.shutdown()
        with self.assertRaisesRegex(OSError, '其他窗口'):
            stale.save()
        stale.shutdown()
        state = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertIsNone(state['library'])
        self.assertEqual(state['theme'], 'dark')
        self.assertEqual(state['tasks'][0]['id'], 'kept')

    def test_read_failure_keeps_file_and_releases_writer(self):
        self.path.write_bytes(b'{"theme":"dark","storage_id":"original"}')
        with patch.object(Path, 'read_text', side_effect=PermissionError('locked')):
            with self.assertRaisesRegex(OSError, '无法读取配置'):
                self.open()
        self.assertEqual(self.path.read_bytes(), b'{"theme":"dark","storage_id":"original"}')
        service = self.open()
        self.assertEqual(service.config['storage_id'], 'original')
        self.assertEqual(service.config['theme'], 'dark')

    def test_invalid_config_never_replaced_even_after_multiple_starts(self):
        for content in (b'', b'{', b'null', b'[]', b'\xff'):
            with self.subTest(content=content):
                self.path.write_bytes(content)
                with self.assertRaisesRegex(OSError, '格式异常'):
                    self.open()
                self.assertEqual(self.path.read_bytes(), content)
        self.path.unlink()
        self.open().shutdown()

    def test_init_and_final_save_errors_release_writer(self):
        with patch('core.service.ThreadPoolExecutor', side_effect=RuntimeError('startup')):
            with self.assertRaisesRegex(RuntimeError, 'startup'):
                self.open()
        service = self.open()
        with patch('core.service.atomic_json', side_effect=OSError('full')):
            with self.assertRaisesRegex(OSError, 'full'):
                service.shutdown()
        self.open().shutdown()


if __name__ == '__main__':
    unittest.main()
