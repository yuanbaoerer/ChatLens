"""Offline host upgrades. Use tiny packs, signed by an ephemeral test key."""
import hashlib
import json
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from Cryptodome.PublicKey import ECC

from core import plugins
from core.online_protocol import file_hash, sign_feed
from core.plugin_spec import validate_theme
from core.service import Service
from tests.test_plugins import Body
from tests.test_resources import ASSETS


KEY = 'sensevoice'
THEME = dict(type='theme', id='sun-test', name='海蓝', light='#226395', dark='#99CAFF',
             description='浅色与深色测试主题', version='1.0.0')


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(plugins, 'VERSION', '2.0.1'))
        self.pin, self.original = self.voice('1.0.0')
        self.enterContext(patch.dict(plugins.CATALOG, {KEY: dict(plugins.CATALOG[KEY], **self.pin)}))
        self.service = Service(ASSETS, self.root/'profile')
        self.addCleanup(self.service.shutdown)
        key = ECC.generate(curve='Ed25519')
        self.secret = key.export_key(format='PEM')
        self.service.online.config['public_key'] = key.public_key().export_key(format='PEM')
        self.fetch = self.enterContext(patch.object(self.service.online, '_bytes'))
        self.request = self.enterContext(patch.object(self.service.online, '_opener')).return_value.open
        self.manager = self.service.plugins

    def voice(self, number, **bounds):
        files = {'plugin.json': json.dumps(dict(id=KEY, version=number)).encode(),
                 'worker.py': b'# inert fixture', 'model/test': b'fixture'}
        path = self.root/f'Moect-SenseVoice-{number}.zip'
        with zipfile.ZipFile(path, 'w') as z:
            for name, data in files.items():
                z.writestr(name, data)
        spec = dict(filename=path.name, version=number, size=path.stat().st_size, sha256=file_hash(path),
                    files={n:(len(b), hashlib.sha256(b).hexdigest()) for n,b in files.items()})
        if bounds:
            spec['compatibility'] = bounds
        return spec, path

    def offer(self, number, **bounds):
        package, path = self.voice(number, **bounds)
        envelope = sign_feed(dict(schema='moect-plugin-v1', id=KEY, package=package), self.secret)
        self.fetch.return_value = json.dumps(envelope).encode()
        self.request.side_effect = lambda *a, **kw: Body(path.read_bytes())
        self.manager.check(KEY)
        return self.wait()

    def restart(self, host):
        plugins.VERSION = host
        self.manager = self.service.plugins = plugins.Plugins(self.service)

    def wait(self, key=KEY):
        deadline = time.monotonic() + 4
        while (self.manager.operation or self.manager.pending) and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertFalse(self.manager.operation or self.manager.pending)
        return self.manager.states.get(key)

    def act(self, action, key=KEY, **kw):
        self.service.call('plugin_'+action, dict(id=key, **kw))
        return self.wait(key)

    def test_signed_voice_upgrade_preserves_files_blocks_use_and_accepts_fix(self):
        self.assertEqual(self.offer('1.0.1', maxMoect='2.0.1')['version'], '1.0.1')
        self.assertTrue(self.act('install')['enabled'])
        folder = self.manager.root/KEY
        before = {f: f.read_bytes() for f in folder.rglob('*') if f.is_file()}
        self.restart('2.0.2')
        item = self.wait()
        self.assertTrue(item['installed'])
        self.assertFalse(item['supported'] or item['enabled'])
        self.assertIn('下个版本', item['incompatibility'])
        with self.assertRaises(ValueError):
            self.act('toggle', enabled=True)
        with self.assertRaises(ValueError):
            self.manager.require_voice()
        with self.assertRaises(ValueError):
            self.manager.transcription({'plugin':KEY, 'session_scope':'demo'}, lambda:None)
        self.assertEqual(before, {f: f.read_bytes() for f in folder.rglob('*') if f.is_file()})
        self.assertFalse(self.offer('1.0.2', api=2)['updateVersion'])
        with self.assertRaises(ValueError):
            self.act('update', version='1.0.2')
        self.assertEqual(self.offer('1.0.3', minMoect='2.0.2')['updateVersion'], '1.0.3')
        self.assertTrue(self.act('update', version='1.0.3')['enabled'])
        self.assertEqual(self.manager.require_voice(), KEY)
        self.restart('2.0.3')
        self.assertTrue(self.wait()['enabled'])
        self.assertFalse(self.wait()['incompatibility'])

    def test_manual_pack_and_disabled_preference_survive_app_upgrade(self):
        self.offer('1.0.2', minMoect='4.0.0')
        self.assertFalse(self.wait()['supported'])
        with self.assertRaises(ValueError):
            self.act('install')
        self.request.assert_not_called()
        self.manager.import_path(self.original)
        self.assertTrue(self.wait()['enabled'])
        self.restart('3.0.0')
        self.assertTrue(self.wait()['enabled'])
        self.act('toggle', enabled=False)
        with patch.object(plugins, 'PLUGIN_API', 2):
            self.restart('3.0.1')
            self.assertFalse(self.wait()['supported'])
        self.restart('3.0.2')
        self.assertTrue(self.wait()['supported'])
        self.assertFalse(self.wait()['enabled'])
        self.offer('1.0.3', minMoect='3.0.0')
        self.assertFalse(self.act('update',version='1.0.3')['enabled'])
        self.assertEqual(self.wait()['version'],'1.0.3')

    def test_changed_entry_point_same_size_is_not_loaded(self):
        self.manager.import_path(self.original)
        self.assertTrue(self.wait()['enabled'])
        worker = self.manager.root/KEY/'worker.py'
        worker.write_bytes(b'x'*worker.stat().st_size)
        self.restart('2.0.2')
        self.assertFalse(self.wait()['enabled'])
        self.assertEqual(self.wait()['phase'], 'error')
        with self.assertRaises(ValueError):
            self.manager.require_voice()
        self.assertTrue(worker.exists())

    def test_offline_zip_survives_a_newer_bundled_manifest(self):
        self.manager.import_path(self.original)
        self.assertTrue(self.wait()['enabled'])
        updated, _ = self.voice('1.1.0')
        with patch.dict(plugins.OFFLINE_PACKAGES, {KEY:{'1.0.0':self.pin}}), \
                patch.dict(plugins.CATALOG, {KEY:dict(plugins.CATALOG[KEY], **updated)}):
            self.restart('2.1.0')
            self.assertTrue(self.wait()['enabled'])
            self.assertEqual(self.wait()['version'], '1.0.0')
            self.assertEqual(self.manager.active[KEY]['sha256'], self.pin['sha256'])
            self.assertEqual(self.manager.require_voice(), KEY)

    def test_theme_no_longer_selectable_can_be_replaced_or_removed(self):
        key = 'local.' + THEME['id']
        path = self.root/'theme.zip'
        for number, maximum in [('1.0.0','2.0.1'),('1.0.1','2.0.2')]:
            with zipfile.ZipFile(path,'w') as z:
                z.writestr('plugin.json',json.dumps(dict(THEME,version=number,
                                                        compatibility=dict(maxMoect=maximum))))
                z.writestr('LICENSE','MIT')
            self.manager.import_path(path)
            self.assertTrue(self.wait(key)['enabled'])
            self.service.settings({'accent':'plugin:'+key})
            self.restart('2.0.2' if number=='1.0.0' else '2.0.3')
            self.assertFalse(self.wait(key)['supported'])
            self.assertFalse(self.manager.accents())
            with self.assertRaises(ValueError):
                self.service.settings({'accent':'plugin:'+key})
        self.assertIsNone(self.act('uninstall', key))
        self.assertFalse((self.manager.root/key).exists())

    def test_compatibility_validation_and_inclusive_ranges(self):
        self.assertFalse(plugins.incompatibility(THEME))
        for bounds in [None, True, {'api':False}, {'api':0}, {'minMoect':'2'},
                       {'maxMoect':5}, {'minMoect':'2.10.0','maxMoect':'2.9.0'}, {'script':'bad'}]:
            with self.subTest(rule=bounds), self.assertRaises(ValueError):
                validate_theme(json.dumps(dict(THEME,compatibility=bounds)).encode())
        theme = validate_theme(json.dumps(dict(THEME,compatibility=dict(
            api=1,minMoect='2.0.1',maxMoect='2.0.1'))).encode())
        self.assertFalse(plugins.incompatibility(theme))
