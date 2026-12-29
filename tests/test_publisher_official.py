"""Offline lifecycle of a first-party release using synthetic, non-executable archives."""
import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from Cryptodome.PublicKey import ECC

from core.online_protocol import file_hash, sign_feed, signed_payload
from core.plugins import CATALOG, release_path
from core.publisher_official import change_official, read_official

KEY = 'sensevoice'


def register_metrics(case):
    """Register a small inert second channel for this test only."""
    manifest = dict(id='sample-metrics', name='统计工具', version='1.0.0',
                    compatibility={'api':1, 'minMoect':'2.1.0'})
    files = {'plugin.json':json.dumps(manifest).encode(), 'worker.py':b'# fixture',
             'metrics.js':b'// fixture', 'metrics.css':b'/* fixture */', 'LICENSE':b'MIT'}
    path = case.root/'Moect-Metrics-1.0.0.zip'
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    spec = dict(manifest, filename=path.name, description='测试专用',
                size=path.stat().st_size, sha256=file_hash(path),
                files={k:(len(v),hashlib.sha256(v).hexdigest()) for k,v in files.items()})
    case.enterContext(patch.dict(CATALOG, {manifest['id']:spec}))
    return manifest['id'], path


class OfficialTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        key = ECC.generate(curve='Ed25519')
        self.private = key.export_key(format='PEM')
        self.public = key.public_key().export_key(format='PEM')
        self.objects = {}
        self.github = self.enterContext(patch('core.publisher_official.publish_plugin'))
        self.index = release_path(KEY)
        self.package = self.root/'official.zip'
        files = {'plugin.json': b'{"id":"sensevoice","version":"1.0.1"}',
                 'worker.py': b'# inert', 'runtime/mac-universal/fixture': b'mac',
                 'runtime/win-x64/fixture': b'windows'}
        with zipfile.ZipFile(self.package, 'w') as archive:
            for name, raw in files.items():
                archive.writestr(name, raw)
        self.spec = dict(CATALOG[KEY], filename='Moect-SenseVoice-1.0.1.zip', version='1.0.1',
                         sha256=file_hash(self.package), size=self.package.stat().st_size,
                         files={name: (len(raw), hashlib.sha256(raw).hexdigest()) for name, raw in files.items()})
        self.enterContext(patch.dict(CATALOG, {KEY:self.spec}))

    def get(self, path, limit):
        self.assertEqual(path, self.index)
        return self.objects.get(path)

    def put(self, path, key, expected, index=False):
        self.assertEqual(file_hash(path), expected)
        self.assertEqual(index, key == self.index)
        self.objects[key] = path.read_bytes()

    def action(self, action, version='1.0.1', sha=None, key=KEY, **kw):
        return change_official(self, self.public, self.private, 'official_'+action, version,
                               self.spec['sha256'] if sha is None else sha, key=key, **kw)

    def previous(self, version='1.0.0'):
        package = {k:self.spec[k] for k in ('size', 'files')}
        package.update(version=version, filename=f'Moect-SenseVoice-{version}.zip', sha256='1'*64)
        return json.dumps(sign_feed(dict(schema='moect-plugin-v1', id=KEY, package=package), self.private)).encode()

    def test_registered_plugin_uses_its_own_zip_and_channel(self):
        key, path = register_metrics(self)
        self.index = release_path(key)
        self.assertTrue(read_official(self, self.public, key)['canPublish'])
        state = self.action('publish', '', '', path=path, key=key)
        self.assertEqual(self.github.call_args.args[:2], (key, CATALOG[key]))
        self.assertEqual(state, read_official(self, self.public, key))
        self.assertNotIn(release_path(KEY), self.objects)
        self.assertEqual(len(self.objects), 2)

    def test_publish_withdraw_restore(self):
        self.assertTrue(read_official(self, self.public, KEY)['canPublish'])
        progress = Mock()
        state = self.action('publish', '', '', path=self.package, progress=progress)
        self.assertEqual(self.github.call_args.args[:2], (KEY, self.spec))
        self.assertEqual(state, read_official(self, self.public, KEY))
        self.assertTrue(state['canWithdraw'])
        self.assertFalse(state['canPublish'])
        progress.assert_any_call('正在上传官方插件', self.spec['size'], self.spec['size'])
        parts = {k:v for k,v in self.objects.items() if k != self.index}
        self.assertEqual(list(parts.values()), [self.package.read_bytes()])
        self.assertTrue(self.action('withdraw')['withdrawn'])
        with self.assertRaises(ValueError):
            self.action('withdraw')
        self.assertEqual(self.action('restore'), state)
        self.assertEqual(len(self.github.call_args.args), 2)
        self.assertEqual(parts, {k:v for k,v in self.objects.items() if k != self.index})

    def test_previous_envelope_and_update(self):
        original = self.previous()
        self.objects[self.index] = original
        self.assertTrue(read_official(self, self.public, KEY)['canPublish'])
        self.action('withdraw', '1.0.0', '1'*64)
        package = signed_payload(json.loads(original), self.public)['package']
        self.assertEqual(package, signed_payload(json.loads(self.objects[self.index]), self.public)['package'])
        self.action('restore', '1.0.0', '1'*64)
        result = self.action('publish', '1.0.0', '1'*64, path=self.package)
        self.assertEqual(result['version'], '1.0.1')

    def test_stale_wrong_and_older_confirmations(self):
        for number in ('1.0.1','1.1.0'):
            original = self.previous(number)
            self.objects[self.index] = original
            with self.assertRaises(ValueError):
                self.action('publish', number, '1'*64, path=self.package)
            with self.assertRaises(ValueError):
                self.action('withdraw', number, '2'*64)
            self.assertEqual(self.objects, {self.index:original})
        with self.assertRaises(ValueError):
            self.action('withdraw', '1.0.0', '1'*64)

    def test_corrupt_archive_and_unapproved_platform_are_never_uploaded(self):
        other = self.root/'bad.zip'
        other.write_bytes(b'x'*self.spec['size'])
        with self.assertRaises(ValueError):
            self.action('publish', '', '', path=other)
        self.spec['files']['runtime/mac-universal/fixture'] = (3, '0'*64)
        with self.assertRaises(ValueError):
            self.action('publish', '', '', path=self.package)
        self.assertFalse(self.objects)

    def test_concurrent_publish_and_invalid_signature(self):
        latest = self.previous('1.1.0')
        with patch.object(self, 'get', side_effect=[None, latest]):
            with self.assertRaises(ValueError):
                self.action('publish', '', '', path=self.package)
        self.assertNotIn(self.index, self.objects)
        self.objects[self.index] = b'{}'
        with self.assertRaises(ValueError):
            read_official(self, self.public, KEY)

    def test_github_failure_stops_before_distribution(self):
        self.github.side_effect = ValueError('GitHub unavailable')
        with self.assertRaisesRegex(ValueError, 'GitHub'):
            self.action('publish', '', '', path=self.package)
        self.assertFalse(self.objects)

    def test_r2_only_mode_never_creates_a_release(self):
        self.action('publish', '', '', path=self.package, create_release=False)
        self.github.assert_called_once_with(KEY, self.spec, None, None)
        self.assertIn(self.index, self.objects)
