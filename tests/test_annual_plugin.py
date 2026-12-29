"""Built-in preference and compatibility checks against synthetic legacy installs."""
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from core.plugin_spec import validate_id
from core.plugins import CATALOG
from core.service import Service


KEY = 'annual-report'


class AnnualIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.legacy = self.root/'plugins'/KEY

    def open_service(self):
        svc = Service(Path(__file__).resolve().parents[1]/'ui', self.root)
        self.addCleanup(svc.shutdown)
        return svc

    def test_off_by_default_and_persisted_without_installation(self):
        svc = self.open_service()
        self.assertIs(svc.state()['annual_enabled'], False)
        for enabled in (True, False):
            with patch('socket.create_connection', side_effect=AssertionError('network')):
                state = svc.call('settings', dict(annual_enabled=enabled))
            self.assertIs(state['annual_enabled'], enabled)
            self.assertFalse(self.legacy.exists())
            svc.shutdown()
            svc = self.open_service()
            self.assertIs(svc.state()['annual_enabled'], enabled)

    def test_broken_setting_or_failed_save_never_enables_feature(self):
        (self.root/'config.json').write_text(json.dumps({'annual_enabled':'true'}), encoding='utf-8')
        svc = self.open_service()
        for value in ('true', 1, None, []):
            with self.subTest(value=value), self.assertRaises(ValueError):
                svc.call('settings', dict(annual_enabled=value))
        with patch.object(svc, 'save', side_effect=OSError('disk full')):
            svc.call('settings', dict(annual_enabled=False))
            with self.assertRaises(OSError):
                svc.call('settings', dict(annual_enabled=True))
        self.assertIs(svc.state()['annual_enabled'], False)

    def test_legacy_install_cannot_override_builtin_or_enable_it(self):
        self.legacy.mkdir(parents=True)
        worker = self.legacy/'worker.py'
        worker.write_text("raise AssertionError('legacy worker')", encoding='utf-8')
        (self.legacy/'plugin.json').write_text(json.dumps(dict(id=KEY, version='1.0.0')), encoding='utf-8')
        (self.legacy/'report.js').write_text("throw Error('legacy file')", encoding='utf-8')
        svc = self.open_service()
        self.assertIs(svc.state()['annual_enabled'], False)
        self.assertNotIn(KEY, [p['id'] for p in svc.state()['plugins']])
        self.assertNotIn(KEY, CATALOG)
        with self.assertRaises(ValueError):
            validate_id(KEY)
        for action in ('annual_assets', 'plugin_install', 'plugin_check', 'plugin_toggle',
                       'plugin_update', 'plugin_uninstall'):
            with self.subTest(action=action), self.assertRaises(ValueError):
                svc.call(action, dict(id=KEY, enabled=True))
        package = self.root/'old.zip'
        with zipfile.ZipFile(package, 'w') as z:
            for path in self.legacy.iterdir():
                z.write(path, path.name)
        for path in (package, self.legacy):
            with self.subTest(path=path), self.assertRaises(ValueError):
                svc.plugins.import_path(path)
        with patch.object(svc, 'online', Mock(configured=True)):
            svc.plugins.start()
            self.assertNotIn(KEY, svc.plugins.pending)
            self.assertIn('sensevoice', svc.plugins.pending)
        scope = svc.demo()['session_scope']
        svc.call('settings', dict(annual_enabled=True))
        report = svc.call('annual_report', dict(scope=scope, year=2026, mode='personal'))
        self.assertEqual(report['total'], 54)
        self.assertTrue(worker.exists())
