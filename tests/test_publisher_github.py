"""No external requests or real Git credentials in release tests."""
import copy
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from core import publisher_github as gh
from tests.test_publisher_official import register_metrics


class PluginReleaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root/'Moect-SenseVoice-1.0.0.zip'
        self.path.write_bytes(b'test archive')
        self.spec = dict(name='语音转文字', version='1.0.0', filename=self.path.name,
                         size=self.path.stat().st_size, sha256=hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.git = self.enterContext(patch.object(gh.subprocess, 'run'))
        self.git.return_value.stdout = 'password=mock-credential\n'
        self.open = self.enterContext(patch.object(gh.urllib.request, 'build_opener')).return_value.open
        self.open.side_effect = self.reply
        self.release = None
        self.writes = []
        self.login = 'mofan6'
        self.interrupt = False

    def reply(self, req, timeout):
        base = 'https://api.github.com/repos/mofan6/Moect-Plugins/releases'
        url, method = req.full_url, req.method
        self.assertEqual(req.get_header('Authorization'), 'Bearer mock-credential')
        if method != 'GET':
            self.writes.append((method, url))
        if url == 'https://api.github.com/user':
            result = dict(login=self.login)
        elif url == base + '?per_page=50&page=1':
            result = [self.release] if self.release else []
        elif url == base and method == 'POST':
            self.release = result = dict(json.loads(req.data), id=42, assets=[])
            self.assertTrue(result['draft'])
            self.assertFalse(result['prerelease'])
            self.assertEqual(result['make_latest'], 'false')
        elif url == 'https://uploads.github.com/repos/mofan6/Moect-Plugins/releases/42/assets?name=' + self.path.name:
            raw = req.data.read()
            self.assertEqual(req.get_header('Content-length'), str(len(raw)))
            result = dict(name=self.path.name, size=len(raw), state='uploaded',
                          digest='sha256:' + hashlib.sha256(raw).hexdigest())
            self.release['assets'].append(result)
            if self.interrupt:
                raise TimeoutError()
        elif url == base + '/42':
            if method == 'PATCH':
                self.assertEqual(json.loads(req.data), dict(draft=False, prerelease=False, make_latest='false'))
                self.release.update(json.loads(req.data))
            result = self.release
        else:
            self.fail(url)
        return io.BytesIO(json.dumps(result).encode())

    def publish(self):
        return gh.publish_plugin('sensevoice', self.spec, self.path)

    def test_stream_to_new_draft_verify_and_retry(self):
        url = self.publish()
        self.assertEqual(url, 'https://github.com/mofan6/Moect-Plugins/releases/tag/plugin-sensevoice-v1.0.0')
        self.assertIn('请使用带「插件」页面的 Moect', self.release['body'])
        self.assertIn(self.path.name, self.release['body'])
        self.assertIn(self.spec['sha256'], self.release['body'])
        self.assertEqual(self.publish(), url)
        self.assertEqual(gh.publish_plugin('sensevoice', self.spec), url)
        self.assertEqual([m for m, _ in self.writes], ['POST', 'POST', 'PATCH'])

    def test_main_release_cannot_target_plugin_repository(self):
        from scripts import publish_release
        self.assertEqual(publish_release.APP_REPOSITORY, 'mofan6/Moect')
        with patch('sys.argv', ['publish_release.py', str(self.root), '--repository', 'mofan6/moect-plugins']), \
                patch('sys.stderr', io.StringIO()), self.assertRaises(SystemExit) as stop:
            publish_release.main()
        self.assertEqual(stop.exception.code, 2)
        self.git.assert_not_called()
        self.open.assert_not_called()

    def test_registered_release_is_separate_and_identifies_compatible_hosts(self):
        key, self.path = register_metrics(self)
        self.spec = gh.CATALOG[key]
        url = gh.publish_plugin(key, self.spec, self.path)
        self.assertTrue(url.endswith('/plugin-sample-metrics-v1.0.0'))
        self.assertIn('支持统计工具的 Moect 2.1.0', self.release['body'])
        self.assertEqual(self.release['make_latest'], 'false')

    def test_retry_when_upload_response_lost(self):
        self.interrupt = True
        with self.assertRaisesRegex(ValueError, '网络'):
            self.publish()
        self.assertTrue(self.release['draft'])
        self.publish()
        self.assertFalse(self.release['draft'])
        self.assertEqual([m for m, _ in self.writes], ['POST', 'POST', 'PATCH'])

    def test_conflict_never_overwrites_another_asset(self):
        self.publish()
        original = copy.deepcopy(self.release)
        self.writes.clear()
        for key, bad in [('digest', 'sha256:' + 64*'0'), ('name', 'other.zip'), ('size', 0), ('state', 'starter')]:
            self.release = copy.deepcopy(original)
            self.release['assets'][0][key] = bad
            for draft in (True, False):
                self.release['draft'] = draft
                with self.assertRaisesRegex(ValueError, '不符'):
                    self.publish()
        self.assertFalse(self.writes)

    def test_mismatches_do_not_publish_or_disclose_auth(self):
        with self.assertRaisesRegex(ValueError, '缺少'):
            gh.publish_plugin('sensevoice', self.spec)
        self.login = 'someone'
        with self.assertRaisesRegex(ValueError, '所有者'):
            self.publish()
        self.open.side_effect = HTTPError('', 403, 'mock-credential', {}, None)
        with self.assertRaisesRegex(ValueError, '403') as error:
            self.publish()
        self.assertNotIn('mock-credential', str(error.exception))
        self.path.write_bytes(b'test tamper!')
        self.git.reset_mock()
        with self.assertRaisesRegex(ValueError, '摘要'):
            self.publish()
        self.git.assert_not_called()
        self.assertFalse(self.writes)
