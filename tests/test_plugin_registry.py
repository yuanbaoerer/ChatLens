"""Exercise a third plugin through the real publisher and client without network access."""
import json
import tempfile
import time
import unittest
import zipfile
from hashlib import sha256
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from Cryptodome.PublicKey import ECC

from core.plugin_registry import CATALOG, package_filename, parse_release_tag, release_path, release_tag, release_url
from core.plugin_spec import validate_id
from core.plugins import Plugins, RECEIPT, read_release
from core.publisher_official import change_official, inspect_runtime, read_official
from tests.test_plugins import Body


KEY = 'sample-tool'


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        signer = ECC.generate(curve='Ed25519')
        self.secret = signer.export_key(format='PEM')
        self.public = signer.public_key().export_key(format='PEM')
        self.github = self.enterContext(patch('core.publisher_official.publish_plugin'))
        self.origin = {}
        self.original, spec = self.package('1.0.0')
        self.enterContext(patch.dict(CATALOG, {KEY: spec}))
        online = Mock(configured=True, hosts={'sample.invalid'})
        online.config = {'endpoint':'https://sample.invalid/updates', 'public_key':self.public}
        online._bytes.side_effect = lambda url, limit: self.origin[urlsplit(url).path[1:]]
        online._opener.return_value.open.side_effect = lambda req, **kw: Body(self.origin[urlsplit(req.full_url).path[1:]])
        self.service = SimpleNamespace(root=self.root/'profile', online=online, config={'tasks':[]},
                                       lock=RLock(), _closed=False)
        self.service.root.mkdir()
        self.client = Plugins(self.service)

    def package(self, version):
        manifest = dict(id=KEY, version=version, name='测试工具', description='测试更新流程')
        files = {'plugin.json':json.dumps(manifest).encode(), 'LICENSE':b'Test', 'worker.py':b'# inert'}
        target = self.root/f'Moect-SampleTool-{version}.zip'
        with zipfile.ZipFile(target, 'w') as archive:
            for name, raw in files.items():
                archive.writestr(name, raw)
        return target, dict(manifest, filename=target.name, size=target.stat().st_size,
                            sha256=sha256(target.read_bytes()).hexdigest(),
                            files={name:(len(raw),sha256(raw).hexdigest()) for name,raw in files.items()})

    def get(self, key, limit):
        return self.origin.get(key)

    def put(self, path, key, expected, index=False):
        raw = path.read_bytes()
        self.assertEqual(sha256(raw).hexdigest(), expected)
        self.assertEqual(index, key == release_path(KEY))
        self.origin[key] = raw

    def publish(self, action, **kw):
        state = read_official(self, self.public, KEY)
        return change_official(self, self.public, self.secret, 'official_'+action, state['version'],
                               state['sha256'], key=KEY, **kw)

    def act(self, action, **kw):
        self.client.perform('plugin_'+action, dict(id=KEY, **kw))
        if self.client.pending:
            self.client._run_checks()
        deadline = time.monotonic()+5
        while self.client.operation and time.monotonic()<deadline:
            time.sleep(.01)
        self.assertFalse(self.client.operation)
        row, = [r for r in self.client.snapshot() if r['id'] == KEY]
        self.assertEqual(row['phase'], 'idle', row)
        self.assertFalse(row['checkError'])
        return row

    def test_whole_release_lifecycle_with_one_registration(self):
        with self.assertRaises(ValueError):
            validate_id(KEY)
        self.assertEqual(parse_release_tag(release_tag(KEY,'1.0.0')), (KEY,'1.0.0'))
        self.publish('publish', path=self.original)
        self.assertTrue(self.act('install')['enabled'])
        self.act('toggle',enabled=False)
        new, _ = self.package('1.1.0')
        self.assertEqual(new.name, package_filename(KEY,'1.1.0'))
        checked = inspect_runtime(new,'1.1.0',KEY)
        self.assertFalse(self.act('check')['updateVersion'])
        self.publish('publish', path=new, reviewed=checked, create_release=False)
        self.assertEqual(self.github.call_args.args[0], KEY)
        row = self.act('check')
        self.assertEqual((row['version'],row['updateVersion']), ('1.0.0','1.1.0'))
        self.assertEqual(row['manualUrl'],release_url(KEY,'1.1.0'))
        self.assertFalse(self.act('update',version='1.1.0')['enabled'])
        self.client = Plugins(self.service)
        self.assertFalse(self.client.states[KEY]['enabled'])
        self.assertEqual(self.act('toggle',enabled=True)['version'],'1.1.0')
        self.publish('withdraw')
        self.assertTrue(self.act('check')['enabled'])
        self.assertTrue(self.act('uninstall')['unlisted'])
        self.publish('restore')
        self.assertFalse(self.act('check')['unlisted'])
        self.assertTrue(self.act('install')['enabled'])
        self.assertTrue((self.client.root/KEY/RECEIPT).is_file())
        for key in set(CATALOG)-{KEY}:
            self.assertNotIn(release_path(key),self.origin)
            with self.assertRaises(ValueError):
                read_release(self.origin[release_path(KEY)],key,self.public)

    def test_invalid_targets_and_mixed_up_reviews_cannot_publish(self):
        for key in (None, 'unknown', '../sample-tool'):
            with self.assertRaises(ValueError):
                read_official(self,self.public,key)
        self.assertFalse(self.origin)
        self.publish('publish', path=self.original)
        before = self.origin.copy()
        path, spec = self.package('1.1.0')
        with self.assertRaises(ValueError):
            self.publish('publish', path=path, reviewed=dict(spec,id='sensevoice'), create_release=False)
        with self.assertRaises(ValueError):
            self.publish('publish', path=self.original, reviewed=spec, create_release=False)
        self.assertEqual(before,self.origin)
        self.github.assert_called_once()
