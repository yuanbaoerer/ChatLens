"""Round trip the actual community publisher and app against an in-memory origin."""
import hashlib
import io
import json
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from Cryptodome.PublicKey import ECC

from core.plugin_catalog import CATALOG_PATH
from core.online_protocol import sign_feed
from core.plugins import CATALOG, Plugins
from core.service import Service
from core.themes import theme_archive
from scripts import publish_community as publisher

KEY = 'ocean-blue'


class Response(io.BytesIO):
    status = 200
    headers = {}


class CommunityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.svc = Service(Path('ui').resolve(), self.root/'state')
        self.addCleanup(self.svc.shutdown)
        key = ECC.generate(curve='Ed25519')
        self.secret = key.export_key(format='PEM')
        self.public = key.public_key().export_key(format='PEM')
        self.svc.online.config['public_key'] = self.public
        self.origin = {}
        self.enterContext(patch.object(publisher, 'publish_plugin'))
        self.enterContext(patch.object(publisher, 'fetch_catalog', side_effect=self.read_catalog))
        self.enterContext(patch.object(self.svc.online, '_bytes', side_effect=lambda url, cap: self.origin[urlsplit(url).path[1:]]))
        self.download = self.enterContext(patch.object(self.svc.online, '_opener')).return_value.open
        self.download.side_effect = self.fetch
        self.publish(init=True)

    def put(self, path, name, expected, index=False):
        raw = path.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), expected)
        self.assertEqual(index, name == CATALOG_PATH)
        self.origin[name] = raw

    def get(self, name, size):
        return self.origin[name][:size]

    def read_catalog(self, client, public_key):
        if CATALOG_PATH in self.origin:
            return publisher.parse_catalog(self.origin[CATALOG_PATH], public_key)

    def fetch(self, req, **kw):
        return Response(self.origin[urlsplit(req.full_url).path[1:]])

    def publish(self, **kwargs):
        publisher.publish(self, self.public, self.secret, **kwargs)

    def package(self, version='1.0.0', light='#226395', repo='demo/colors', *, key=KEY, commit='a'*40):
        theme = dict(id=key, type='theme', name='海洋蓝', description='深海与晴空的配色组合',
                     version=version, light=light, dark='#99caff')
        with patch.object(publisher.urllib.request, 'build_opener') as opener:
            opener.return_value.open.side_effect = [Response(json.dumps(theme).encode()), Response(b'MIT')]
            return publisher.build_package(repo, commit, key, version, self.root)

    def wait(self):
        manager = self.svc.plugins
        end = time.monotonic()+5
        while (manager.pending or manager.operation) and time.monotonic()<end:
            time.sleep(.01)
        self.assertFalse(manager.pending or manager.operation)
        return next((item for item in manager.snapshot() if item['id']==KEY), None)

    def act(self, action, **kwargs):
        self.svc.call('plugin_'+action, {'id':KEY, **kwargs})
        return self.wait()

    def refresh(self):
        self.svc.plugins.check(KEY)
        return self.wait()

    def restart_offline(self):
        from core.online import OnlineChannel
        self.svc.shutdown()
        self.enterContext(patch.object(OnlineChannel, '_bytes', side_effect=OSError('offline')))
        original = OnlineChannel.__init__
        def using_fixture(channel, service):
            original(channel, service)
            channel.config['public_key'] = self.public
        with patch.object(OnlineChannel, '__init__', using_fixture):
            self.svc = Service(Path('ui').resolve(), self.root/'state')
        self.addCleanup(self.svc.shutdown)

    def test_release_link_follows_each_approved_version_and_survives_withdrawal(self):
        base = 'https://github.com/demo/colors/releases/tag/'
        self.publish(package=self.package(), release_tag='themes/v1.0.0+blue')
        self.assertEqual(self.refresh()['releaseUrl'], base+'themes%2Fv1.0.0%2Bblue')
        self.assertTrue(self.act('install')['installed'])
        with self.assertRaises(ValueError):
            self.publish(package=self.package(key='mint-green', repo='DEMO/Colors'), release_tag='mint-v1')
        self.publish(package=self.package(key='mint-green', repo='demo/mint'), release_tag='mint-v1')
        for number, commit in [('1.0.1','b'*40), ('1.0.2','c'*40)]:
            self.publish(package=self.package(number, commit=commit), release_tag='v'+number)
            item = self.act('check')
            self.assertEqual(item['updateVersion'], number)
            self.assertEqual(item['releaseUrl'], base+'v'+number)
            self.assertEqual(self.act('update', version=number)['version'], number)
            self.assertEqual(sum(p['id'] == KEY for p in self.svc.plugins.snapshot()), 1)
        self.publish(withdraw=KEY)
        self.assertFalse(self.refresh()['releaseUrl'])
        self.publish(restore=KEY)
        self.refresh()
        self.assertEqual(self.act('uninstall')['releaseUrl'], base+'v1.0.2')
        self.publish(package=self.package('1.0.3'))
        self.assertFalse(self.refresh()['releaseUrl'])
        self.assertEqual(set(self.read_catalog(self, self.public)['releases']), {'mint-green'})
        self.restart_offline()
        self.assertFalse(self.wait()['releaseUrl'])
        mint = next(p for p in self.svc.plugins.snapshot() if p['id']=='mint-green')
        self.assertEqual(mint['releaseUrl'], 'https://github.com/demo/mint/releases/tag/mint-v1')

    def test_old_catalog_and_unbound_release_links_fall_back_to_mirror(self):
        self.publish(package=self.package())
        catalog = self.read_catalog(self, self.public)
        self.assertNotIn('releases', catalog)
        self.assertFalse(self.refresh()['releaseUrl'])
        ref = dict(tag='v1.0.0', version='1.0.0', commit='a'*40)
        for invalid in (dict(ref, version='1.0.1'), dict(ref, commit='b'*40),
                        dict(ref, tag='../other'), dict(ref, repo='other/owner'), 'not-a-reference'):
            with self.subTest(invalid=invalid):
                catalog['revision'] += 1
                catalog['releases'] = {KEY:invalid}
                self.origin[CATALOG_PATH] = json.dumps(sign_feed(catalog, self.secret)).encode()
                self.assertFalse(self.refresh()['releaseUrl'])
                self.assertEqual(self.svc.plugins.revision, catalog['revision'])
        self.assertTrue(self.act('install')['installed'])

    def test_invalid_release_tags_never_publish(self):
        package = self.package()
        for tag in ('', 42, 'a' * 129, 'v1/../private', 'v1?preview', 'v1#abc', 'https://example.com',
                    'v1%2Ftest', 'a/.hidden', 'a/b.lock', 'v1//test'):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                self.publish(package=package, release_tag=tag)
        publisher.publish_plugin.assert_not_called()
        self.assertEqual(set(self.origin), {CATALOG_PATH})

    def test_startup_failure_is_silent_and_retry_requires_manual_check(self):
        self.publish(package=self.package())
        self.refresh()
        original = self.act('install')
        self.publish(package=self.package('1.0.1'))
        with patch.object(self.svc.online, '_bytes', side_effect=TimeoutError()):
            self.svc.plugins.start()
            self.assertEqual(self.wait(), original)
        self.svc.plugins.start()
        self.assertEqual(self.wait(), original)
        item = self.act('check')
        self.assertEqual(item['version'], '1.0.0')
        self.assertEqual(item['updateVersion'], '1.0.1')
        self.assertFalse(item['checkError'])


    def test_install_upgrade_offline_and_withdraw(self):
        self.publish(package=self.package())
        self.assertFalse(self.refresh()['installed'])
        self.assertTrue(self.act('install')['enabled'])
        self.svc.settings({'accent': 'plugin:'+KEY})
        self.assertEqual(self.svc.appearance()['primary'], '#226395')
        self.assertIn('#226395', theme_archive('<style>body{color:#7f56d9}</style>', self.svc.export_theme()))
        self.publish(package=self.package('1.0.1','#246183'))
        self.assertEqual(self.act('check')['updateVersion'],'1.0.1')
        self.assertEqual(self.act('update',version='1.0.1')['version'],'1.0.1')
        self.assertEqual(self.svc.appearance()['primary'],'#246183')
        self.svc.plugins = Plugins(self.svc)
        self.assertEqual(self.svc.appearance()['primary'],'#246183')
        self.publish(withdraw=KEY)
        self.assertTrue(self.refresh()['unlisted'])
        self.assertEqual(self.svc.appearance()['primary'],'#246183')
        self.assertFalse(self.act('toggle',enabled=False)['enabled'])
        self.assertEqual(self.svc.state()['accent'],'violet')
        self.assertTrue(self.act('toggle',enabled=True)['enabled'])
        self.svc.settings({'accent':'plugin:'+KEY})
        self.restart_offline()
        self.assertTrue(self.wait()['unlisted'])
        self.assertEqual(self.svc.appearance()['primary'],'#246183')
        self.assertIsNone(self.act('uninstall'))
        self.assertFalse((self.svc.plugins.root/KEY).exists())
        self.assertEqual(self.svc.state()['accent'],'violet')
        self.assertEqual([p['id'] for p in self.svc.plugins.snapshot()],list(CATALOG))

    def test_install_rechecks_withdrawal_even_when_catalog_was_just_loaded(self):
        self.publish(package=self.package())
        self.assertFalse(self.refresh()['installed'])
        self.publish(withdraw=KEY)
        self.assertIsNone(self.act('install'))
        self.download.assert_not_called()
        self.assertFalse((self.svc.plugins.root/KEY).exists())

    def test_changed_package_requires_new_install_click(self):
        self.publish(package=self.package())
        self.assertEqual(self.refresh()['version'], '1.0.0')
        self.publish(package=self.package('1.0.1'))
        item = self.act('install')
        self.assertEqual(item['version'], '1.0.1')
        self.assertFalse(item['installed'])
        self.download.assert_not_called()
        self.assertTrue(self.act('install')['installed'])
        self.download.assert_called_once()

    def test_withdrawn_update_keeps_installed_version(self):
        self.publish(package=self.package())
        self.refresh()
        self.assertTrue(self.act('install')['enabled'])
        self.svc.settings({'accent':'plugin:'+KEY})
        self.publish(package=self.package('1.0.1','#246183'))
        self.assertEqual(self.act('check')['updateVersion'], '1.0.1')
        self.publish(withdraw=KEY)
        self.download.reset_mock()
        item = self.act('update', version='1.0.1')
        self.download.assert_not_called()
        self.assertTrue(item['unlisted'])
        self.assertFalse(item['updateVersion'])
        self.assertEqual(item['version'], '1.0.0')
        self.assertTrue(item['enabled'])
        self.assertEqual(self.svc.appearance()['primary'], '#226395')

    def test_unreachable_catalog_blocks_online_install_until_retry(self):
        self.publish(package=self.package())
        self.refresh()
        with patch.object(self.svc.online, '_bytes', side_effect=OSError('offline')):
            item = self.act('install')
        self.assertFalse(item['installed'])
        self.assertEqual(item['phase'], 'error')
        self.download.assert_not_called()
        self.assertTrue(self.act('install')['installed'])

    def test_local_import_survives_catalog_collision_and_withdrawal(self):
        key = 'local.'+KEY
        def local():
            self.wait()
            return next((p for p in self.svc.plugins.snapshot() if p['id']==key),None)
        path, _ = self.package()
        self.svc.plugins.import_path(path)
        self.assertTrue(local()['local'])
        self.assertTrue(local()['enabled'])
        self.svc.settings({'accent':'plugin:'+key})
        self.publish(package=self.package('2.0.0','#246183'))
        self.assertFalse(self.refresh()['installed'])
        self.assertFalse(local()['updateVersion'])
        self.assertEqual(self.svc.appearance()['primary'],'#226395')
        self.svc.plugins = Plugins(self.svc)
        self.assertTrue(local()['installed'])
        self.publish(withdraw=KEY)
        self.assertIsNone(self.refresh())
        self.assertTrue(local()['enabled'])
        self.svc.call('plugin_toggle',{'id':key,'enabled':False})
        folder=self.root/'custom'
        folder.mkdir()
        with zipfile.ZipFile(path) as z:
            for name in ('plugin.json','LICENSE'):
                (folder/name).write_bytes(z.read(name))
        self.svc.plugins.import_path(folder)
        self.assertFalse(local()['enabled'])
        self.restart_offline()
        self.assertFalse(local()['enabled'])
        self.svc.call('plugin_toggle',{'id':key,'enabled':True})
        self.assertTrue(local()['enabled'])
        self.svc.call('plugin_uninstall',{'id':key})
        self.assertIsNone(local())
        self.assertTrue((folder/'plugin.json').is_file())
        self.download.assert_not_called()

    def test_local_theme_rejects_code_and_invalid_files(self):
        path, _ = self.package()
        with zipfile.ZipFile(path, 'a') as z:
            z.writestr('worker.py',b'pass')
        with self.assertRaises(ValueError):
            self.svc.plugins.import_path(path)
        folder=self.root/'custom'
        folder.mkdir()
        (folder/'LICENSE').write_text('MIT')
        (folder/'plugin.json').write_text('{"id":"personal","version":"1.0.0","type":"script"}')
        with self.assertRaises(ValueError):
            self.svc.plugins.import_path(folder)
        self.assertEqual([p['id'] for p in self.svc.plugins.snapshot()],list(CATALOG))

    def test_known_theme_does_not_fall_back_to_unverified_local_copy(self):
        path,entry = self.package()
        self.publish(package=(path,entry))
        self.refresh()
        with zipfile.ZipFile(path) as z:
            theme=json.loads(z.read('plugin.json'))
        with zipfile.ZipFile(path,'w') as z:
            z.writestr('plugin.json',json.dumps(dict(theme,light='#226396')))
            z.writestr('LICENSE','MIT')
        self.svc.plugins.import_path(path)
        self.assertEqual(self.wait()['phase'],'error')
        self.assertFalse(self.svc.plugins.accents())
        self.assertNotIn('local.'+KEY,self.svc.plugins.states)

    def test_modified_files_rollback_and_bad_signature(self):
        old = self.origin[CATALOG_PATH]
        path, entry = self.package()
        self.publish(package=(path,entry))
        self.assertIsNotNone(self.refresh())
        new = self.origin[CATALOG_PATH]
        for invalid in [old, new[:-4]+b'xxx}', b'{}']:
            self.origin[CATALOG_PATH]=invalid
            self.assertIsNotNone(self.refresh())
            self.assertFalse(self.act('install')['installed'])
            self.download.assert_not_called()
        self.origin[CATALOG_PATH]=new
        self.svc.plugins.import_path(path)
        self.assertTrue(self.wait()['installed'])
        (self.svc.plugins.root/KEY/'plugin.json').write_bytes(b'{}')
        self.svc.plugins=Plugins(self.svc)
        self.assertFalse(self.wait()['enabled'])
        with self.assertRaises(ValueError):
            self.svc.settings({'accent':'plugin:'+KEY})

    def test_tampered_package_cannot_install(self):
        self.publish(package=self.package())
        self.refresh()
        key = next(k for k in self.origin if k.endswith('.part000'))
        blob = self.origin[key]
        self.origin[key] = bytes([blob[0]^1]) + blob[1:]
        state = self.act('install')
        self.assertFalse(state['installed'])
        self.assertEqual(state['phase'], 'error')
        self.assertFalse((self.svc.plugins.root/KEY).exists())
        self.assertFalse(self.svc.plugins.accents())

    def test_offline_and_service_restart(self):
        self.publish(package=self.package())
        self.svc.plugins.start()
        self.assertFalse(self.wait()['installed'])
        self.act('install')
        self.svc.settings({'accent':'plugin:'+KEY})
        self.restart_offline()
        self.assertEqual(self.svc.appearance()['primary'], '#226395')
        self.assertTrue(self.refresh()['enabled'])
        self.assertTrue(self.wait()['checkError'])
        self.act('uninstall')
        self.assertEqual(self.svc.state()['accent'],'violet')

    def test_cannot_replace_existing_id_or_version(self):
        self.publish(package=self.package())
        with self.assertRaises(ValueError):
            self.publish(package=self.package())
        with self.assertRaises(ValueError):
            self.publish(package=self.package('2.0.0',repo='other/colors'))
        with self.assertRaises(ValueError):
            self.package('2.0.0',light='#eeeeee')
