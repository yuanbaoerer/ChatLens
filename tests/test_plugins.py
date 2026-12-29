"""Lifecycle checks use tiny local fixtures. No network, user plugins or models."""
import hashlib
import io
import json
import sqlite3
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from Cryptodome.PublicKey import ECC
from core import plugins
from core.online_protocol import sign_feed
from core.service import Cancelled, Service
from core.transcription import Transcriber
from tests.test_resources import ASSETS


class Body(io.BytesIO):
    status = 200
    headers = {}


class SlowBody(Body):
    def __init__(self, data):
        super().__init__(data)
        self.entered = threading.Event()
        self.release = threading.Event()

    def read1(self, n):
        self.entered.set()
        self.release.wait(3)
        return super().read1(n)


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.contents = {'plugin.json': b'{"id":"sensevoice","version":"1.0.0"}',
                         'worker.py': b'# synthetic only\n', 'model/test': b'fixture'}
        self.package = self.root/'test.zip'
        self.write_zip(self.contents)
        test = dict(plugins.CATALOG['sensevoice'], **self.package_spec('1.0.0', self.contents))
        self.enterContext(patch.dict(plugins.CATALOG, sensevoice=test))
        self.svc = Service(ASSETS, self.root/'state')
        self.addCleanup(self.svc.shutdown)
        self.host = self.svc.plugins
        self.dest = self.host.root/'sensevoice'

    def write_zip(self, files):
        with zipfile.ZipFile(self.package, 'w') as z:
            for name, data in files.items():
                z.writestr(name, data)

    def package_spec(self, version, files):
        return dict(version=version, filename=f'Moect-SenseVoice-{version}.zip', size=self.package.stat().st_size,
                    sha256=hashlib.sha256(self.package.read_bytes()).hexdigest(),
                    files={k:(len(b), hashlib.sha256(b).hexdigest()) for k,b in files.items()})

    def state(self):
        return next(p for p in self.svc.call('state', {})['plugins'] if p['id']=='sensevoice')

    def act(self, action, **values):
        return self.svc.call('plugin_'+action, dict(id='sensevoice', **values))

    def wait(self, phase='idle'):
        deadline = time.monotonic()+5
        while (self.host.operation or self.host.pending) and time.monotonic()<deadline:
            time.sleep(.01)
        self.assertFalse(self.host.operation or self.host.pending)
        self.assertFalse(self.state()['checking'])
        self.assertEqual(self.state()['phase'], phase, self.state())
        self.assertFalse(list(self.host.root.glob('.install-*')))

    def test_import_folder_zip_and_restart(self):
        self.assertFalse(self.state()['installed'])
        self.assertFalse(self.host.root.exists())
        with self.assertRaises(ValueError):
            self.svc.call('plugin_import', {'path':str(self.package)})
        with self.assertRaises(ValueError):
            self.svc.call('plugin_install', {'id':'../test'})
        with self.assertRaises(ValueError):
            self.host.require_voice()
        source = self.root/'离线 插件'
        for name, data in self.contents.items():
            path = source/'插件包'/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.host.import_path(source)
        self.wait()
        self.assertTrue(self.state()['enabled'])
        job = self.svc._new_job('export', 'synthetic', plugin=self.host.require_voice(), session_scope='scope')
        with self.assertRaises(ValueError):
            self.act('uninstall')
        with self.assertRaises(ValueError):
            self.act('toggle', enabled=False)
        with self.host.transcription(job, lambda: None) as asr:
            self.assertIsNone(asr.process)
        self.svc.cancel(job['id'])
        self.act('toggle', enabled=False)
        self.assertFalse(plugins.Plugins(self.svc).snapshot()[0]['enabled'])
        self.act('toggle', enabled=True)
        self.assertTrue(plugins.Plugins(self.svc).snapshot()[0]['enabled'])
        self.act('uninstall')
        self.wait()
        self.assertFalse(self.dest.exists())
        self.assertTrue((source/'插件包'/'plugin.json').is_file())
        self.write_zip({'wrapped/'+k:v for k,v in self.contents.items()})
        self.host.import_path(self.package)
        self.wait()
        self.assertTrue(self.state()['enabled'])

    def test_missing_installation_repair_preserves_unrelated_files(self):
        self.host.import_path(self.package)
        self.wait()
        (self.dest/'model/test').unlink()
        self.host = self.svc.plugins = plugins.Plugins(self.svc)
        self.assertFalse(self.state()['enabled'])
        self.assertEqual(self.state()['phase'], 'error')
        (self.dest/'plugin.json').unlink()
        self.host.import_path(self.package)
        self.wait()
        self.assertTrue(self.state()['enabled'])
        extra = self.dest/'notes.txt'
        extra.write_bytes(b'mine')
        self.host.import_path(self.package)
        self.wait('error')
        self.act('uninstall')
        self.wait('error')
        self.assertEqual(extra.read_bytes(), b'mine')

    def test_only_native_packages_require_matching_architecture(self):
        with patch.object(plugins, 'runtime_tag', return_value=None):
            self.assertTrue(plugins.platform_files(plugins.CATALOG['sensevoice']))
            with self.assertRaises(ValueError):
                plugins.platform_files({'files': {'runtime/win-x64/dll': (1, '')}})

    def test_untrusted_file_or_corrupt_update_cannot_replace_installed_plugin(self):
        self.host.import_path(self.package)
        self.wait()
        self.write_zip({**self.contents, '../other': b'injected'})
        with self.assertRaises(ValueError):
            self.host.import_path(self.package)
        self.write_zip({**self.contents, 'worker.py': b'x'*len(self.contents['worker.py'])})
        self.host.import_path(self.package)
        self.wait('error')
        self.assertTrue(self.state()['enabled'])
        self.assertEqual((self.dest/'worker.py').read_bytes(), self.contents['worker.py'])
        with self.assertRaises(ValueError):
            self.svc.set_export_directory(self.dest)
        (self.dest/'worker.py').write_bytes(b'tampered')
        with self.assertRaises(ValueError):
            plugins.verify_files(self.dest,plugins.CATALOG['sensevoice'])

    def test_windows_runtime_follows_process_architecture(self):
        with patch.object(plugins.sys, 'platform', 'win32'), patch('platform.machine', return_value='ARM64'):
            with patch('sysconfig.get_platform', return_value='win-amd64'):
                self.assertEqual(plugins.runtime_tag(), 'win-x64')
            with patch('sysconfig.get_platform', return_value='win-arm64'):
                self.assertIsNone(plugins.runtime_tag())

    def test_download_verify_retry_cancel(self):
        data = self.package.read_bytes()
        slow = SlowBody(data)
        with patch.object(self.host, '_latest', return_value=dict(plugins.CATALOG['sensevoice'], withdrawn=False)), patch.object(self.svc.online, '_opener') as opener:
            request = opener.return_value.open
            request.side_effect = [TimeoutError(), TimeoutError(), Body(data[:-1]), Body(data[:-1]),
                                   slow, Body(data)]
            self.act('install')
            self.wait('error')
            self.assertIn('网络',self.state()['error'])
            self.assertTrue(request.call_args.args[0].full_url.startswith('https://updates.motanseat.asia/plugins/'))
            self.act('install')
            self.wait('error')
            self.assertFalse(self.dest.exists())
            self.act('install')
            self.assertTrue(slow.entered.wait(2))
            with self.assertRaises(ValueError):
                self.act('install')
            self.act('cancel')
            self.assertEqual(self.state()['phase'],'cancelling')
            slow.release.set()
            self.wait()
            self.assertFalse(self.dest.exists())
            self.act('install')
            self.wait()
            self.assertTrue(self.state()['enabled'])
            request.reset_mock()
            request.side_effect = [Body(data[:-30]), Body(data[-30:-10]), Body(data[-30:])]
            with patch.object(plugins, 'PART_SIZE', len(data)-30):
                self.act('install')
                self.wait()
            self.assertEqual([c.args[0].full_url.split('.')[-1] for c in request.call_args_list],
                             ['part000', 'part001', 'part001'])

    def prepare_update(self):
        key = ECC.generate(curve='Ed25519')
        self.svc.online.config['public_key'] = key.public_key().export_key(format='PEM')
        def signed(version, files):
            feed = dict(schema='moect-plugin-v1', id='sensevoice', package=self.package_spec(version, files))
            return json.dumps(sign_feed(feed, key.export_key(format='PEM'))).encode()
        self.original = signed('1.0.0', self.contents)
        self.fetch = self.enterContext(patch.object(self.svc.online, '_bytes'))
        self.request = self.enterContext(patch.object(self.svc.online, '_opener')).return_value.open
        self.host.import_path(self.package)
        self.wait()
        updated = {**self.contents, 'plugin.json': b'{"id":"sensevoice","version":"1.0.1"}',
                   'worker.py': b'def transcribe(path): return "updated"\n'}
        self.write_zip(updated)
        self.fetch.return_value = signed('1.0.1', updated)
        self.request.return_value = Body(self.package.read_bytes())

    def test_withdrawn_release_is_hidden_and_never_falls_back_to_bundled_download(self):
        self.prepare_update()
        self.act('uninstall')
        self.wait()
        from core.online_protocol import signed_payload
        payload = signed_payload(json.loads(self.original), self.svc.online.config['public_key'])
        key = ECC.generate(curve='Ed25519')
        self.svc.online.config['public_key'] = key.public_key().export_key(format='PEM')
        def listing(withdrawn):
            return json.dumps(sign_feed(dict(payload, withdrawn=withdrawn), key.export_key(format='PEM'))).encode()
        self.fetch.return_value = listing(True)
        self.act('install')
        self.wait('error')
        self.assertTrue(self.state()['unlisted'])
        self.request.assert_not_called()
        self.fetch.return_value = listing(False)
        self.host.check('sensevoice')
        self.wait('error')
        self.assertFalse(self.state()['unlisted'])

    def test_withdrawal_only_stops_online_distribution(self):
        self.prepare_update()
        with patch.object(self.host, '_latest', return_value={'withdrawn':True}):
            self.act('check')
            self.wait()
        self.assertTrue(self.state()['unlisted'])
        self.assertEqual(self.host.require_voice(), 'sensevoice')
        self.act('toggle', enabled=False)
        self.assertFalse(self.state()['enabled'])
        self.act('toggle', enabled=True)
        self.assertEqual(self.host.require_voice(), 'sensevoice')
        with self.assertRaises(ValueError):
            self.act('install')
        self.act('uninstall')
        self.wait()
        self.assertTrue(self.state()['unlisted'])
        self.assertFalse(self.state()['installed'])
        self.request.assert_not_called()

    def test_official_online_install_requires_fresh_listing(self):
        self.prepare_update()
        self.act('uninstall')
        self.wait()
        self.fetch.side_effect = OSError('offline')
        self.act('install')
        self.wait('error')
        self.assertFalse(self.state()['installed'])
        self.request.assert_not_called()

    def test_only_desktop_startup_checks_once_and_network_failure_preserves_update(self):
        self.prepare_update()
        def respond(url, limit):
            if 'sensevoice' in url:
                return self.fetch.return_value
            raise TimeoutError()
        self.fetch.side_effect = respond
        with patch.object(self.svc.online, 'check'):
            self.svc.call('online_check', {})
            self.fetch.assert_not_called()
            self.svc.call('online_check', {'startup': True})
            self.wait()
            for _ in range(3):
                self.svc.call('online_check', {'startup': True})
                self.svc.call('state', {})
            self.wait()
        self.assertCountEqual([call.args[0].split('/plugins/')[-1] for call in self.fetch.call_args_list],
                              ['catalog-v1.json', *(key+'/v1.json' for key in plugins.CATALOG)])
        self.fetch.side_effect = TimeoutError()
        before = self.state()
        self.assertEqual(before['updateVersion'], '1.0.1')
        self.assertFalse(before['checking'] or before['checkError'] or before['checkedAt'])
        self.act('check')
        self.wait()
        self.assertTrue(self.state()['checkError'])
        self.assertEqual(self.state()['updateVersion'], '1.0.1')
        self.request.assert_not_called()

    def test_manual_check_joins_slow_startup_request(self):
        entered, release = threading.Event(), threading.Event()
        def fetch(url, limit):
            if 'catalog' not in url:
                entered.set()
                release.wait(3)
            raise TimeoutError()
        with patch.object(self.svc.online, '_bytes', side_effect=fetch) as requests:
            self.host.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertFalse(self.state()['checking'])
                self.host.start()
                self.act('check')
                self.assertTrue(self.state()['checking'])
            finally:
                release.set()
            self.wait()
            self.assertEqual(requests.call_count, len(plugins.CATALOG)+1)
            self.assertTrue(self.state()['checkError'])
            self.act('check')
            self.wait()
            self.assertEqual(requests.call_count, len(plugins.CATALOG)+2)


    def test_signed_update_requires_exact_version_and_preserves_disabled_on_restart(self):
        self.prepare_update()
        self.act('toggle', enabled=False)
        self.act('check')
        self.wait()
        with self.assertRaises(ValueError):
            self.act('update', version='1.0.2')
        self.act('update', version='1.0.1')
        self.wait()
        self.assertFalse(self.state()['updateVersion'])
        plugins.verify_files(self.dest, self.host.active['sensevoice'])
        self.host = self.svc.plugins = plugins.Plugins(self.svc)
        self.assertTrue(self.state()['installed'])
        self.assertFalse(self.state()['enabled'])
        self.assertEqual(self.state()['version'], '1.0.1')
        self.fetch.return_value = self.original
        self.act('check')
        self.wait()
        self.assertFalse(self.state()['updateVersion'])
        self.act('uninstall')
        self.wait()
        self.assertFalse(self.dest.exists())

    def test_updated_worker_and_offline_receipt(self):
        self.prepare_update()
        self.act('check')
        self.wait()
        self.act('update', version='1.0.1')
        self.wait()
        restarted = plugins.Plugins(self.svc)
        job = dict(plugin=restarted.require_voice(), session_scope='new-plugin')
        with restarted.transcription(job, lambda: None) as transcribe:
            self.assertEqual(transcribe(b'sample', self.root/'sample.wav'), 'updated')
        (self.dest/plugins.RECEIPT).write_bytes(b'{}')
        self.assertFalse(plugins.Plugins(self.svc).snapshot()[0]['installed'])

    def test_first_install_and_local_retry_use_the_signed_version(self):
        self.prepare_update()
        self.act('check')
        self.wait()
        self.request.side_effect = TimeoutError()
        self.act('update', version='1.0.1')
        self.wait('error')
        self.host.import_path(self.package)
        self.wait()
        self.assertEqual(plugins.Plugins(self.svc).snapshot()[0]['version'], '1.0.1')
        self.act('uninstall')
        self.wait()
        self.request.side_effect = None
        self.act('install')
        self.wait()
        self.assertEqual(self.state()['version'], '1.0.1')
        self.assertTrue(self.state()['installed'])
        self.assertFalse(self.state()['updateVersion'])

    def test_invalid_signature_and_corrupt_download_leave_old_plugin_usable(self):
        self.prepare_update()
        valid = self.fetch.return_value
        self.fetch.return_value = json.dumps(dict(json.loads(valid), signature='A'*86+'==')).encode()
        self.act('check')
        self.wait()
        self.assertTrue(self.state()['checkError'])
        self.assertFalse(self.state()['updateVersion'])
        self.fetch.return_value = valid
        self.act('check')
        self.wait()
        self.assertFalse(self.state()['checkError'])
        self.assertEqual(self.state()['updateVersion'], '1.0.1')
        self.request.return_value = Body(bytes(self.package.stat().st_size))
        self.act('update', version='1.0.1')
        self.wait('error')
        self.assertEqual(self.state()['version'], '1.0.0')
        self.assertEqual(self.host.require_voice(), 'sensevoice')
        plugins.verify_files(self.dest, plugins.CATALOG['sensevoice'])

    def test_cancel_update_keeps_previous_plugin_and_retry_available(self):
        self.prepare_update()
        self.act('check')
        self.wait()
        slow = self.request.return_value = SlowBody(self.package.read_bytes())
        self.act('update', version='1.0.1')
        try:
            self.assertTrue(slow.entered.wait(2))
            self.act('cancel')
        finally:
            slow.release.set()
        self.wait()
        self.assertEqual(self.state()['updateVersion'], '1.0.1')
        self.assertTrue(self.state()['enabled'])
        plugins.verify_files(self.dest, plugins.CATALOG['sensevoice'])

    def test_locked_or_corrupt_cache_is_skipped_for_rest_of_job(self):
        for scope in ('locked', 'corrupt'):
            with Transcriber(self.dest, self.root, scope, lambda: None) as asr:
                asr.cache.mkdir(parents=True)
                path = asr.cache/'transcripts.sqlite'
                if scope == 'locked':
                    db = sqlite3.connect(path)
                    self.addCleanup(db.close)
                    db.execute('BEGIN EXCLUSIVE')
                else:
                    path.write_bytes(b'not a database')
                with patch.object(asr, '_recognize', return_value='正常'):
                    self.assertEqual(asr(b'a', 'test'), '正常')
                    self.assertIsNone(asr.cache)
                    self.assertEqual(asr(b'b', 'test'), '正常')

    def test_empty_recognition_and_cancellation_do_not_poison_cache(self):
        cancelled = False
        def check():
            if cancelled:
                raise Cancelled()
        with Transcriber(self.dest, self.root, 'test', check) as asr:
            with patch.object(asr, '_recognize', side_effect=['。…', '有效']):
                self.assertEqual(asr(b'a', 'test'), '')
                self.assertEqual(asr(b'a', 'test'), '有效')
            def cancel(wav):
                nonlocal cancelled
                cancelled = True
                return '取消'
            with patch.object(asr, '_recognize', side_effect=cancel):
                with self.assertRaises(Cancelled):
                    asr(b'b', 'test')
            self.assertEqual(asr.db.execute('SELECT text FROM transcript').fetchall(), [('有效',)])

    def test_cache_separates_accounts_and_skips_empty_output(self):
        for scope,expected in [('A',2),('A',1),('B',2)]:
            with Transcriber(self.dest,self.root,scope,lambda:None) as transcribe:
                with patch.object(transcribe,'_recognize',side_effect=lambda wav:'有效' if wav else '') as recog:
                    self.assertEqual(transcribe(b'1','test'),'有效')
                    self.assertEqual(transcribe(b'1','test'),'有效')
                    self.assertEqual(transcribe(b'2',''),'')
                    self.assertEqual(recog.call_count, expected)
