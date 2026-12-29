"""Offline checks of the author-only release reader and its public download paths."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

from core import publisher_upstream as upstream


class Body(io.BytesIO):
    status = 200
    headers = {}


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(upstream.CATALOG, {'sample-metrics':{}}))
        self.entry = dict(id='sea-mist', repo='demo/colors', version='1.0.0', commit='a'*40, name='海雾')
        self.row = dict(tag_name='release/v1.02', name='海雾新版', id=37, draft=False, prerelease=False,
                        body='改进了配色', author={'login': 'demo', 'id': 31}, assets=[
                            dict(id=40, name='theme.ZIP', state='uploaded', digest='sha256:'+'B'*64, size=224),
                            dict(id=42, name='other.zip', state='uploaded', digest=None, size=260),
                            dict(id=41, name='manual.md')])
        self.ref = dict(ref='refs/tags/' + self.row['tag_name'], object=dict(type='commit', sha='b'*40))
        self.token = self.enterContext(patch.object(upstream, '_git_token', return_value='mock-token'))
        self.build = self.enterContext(patch.object(upstream.urllib.request, 'build_opener'))
        self.open = self.build.return_value.open
        self.open.side_effect = self.reply

    def reply(self, req, timeout):
        self.assertEqual(req.get_method(), 'GET')
        self.assertEqual(req.host, 'api.github.com')
        self.assertLessEqual(timeout, 15)
        if req.full_url.endswith('/releases/latest'):
            data = self.row
        elif '/git/ref/tags/' in req.full_url:
            data = self.ref
        else:
            self.fail(req.full_url)
        return Body(json.dumps(data).encode())

    def test_formal_release_resolves_pinned_ref_and_normalizes_zips(self):
        with upstream.discovery_session() as session:
            result = upstream.discover(self.entry, session)
            self.assertEqual(result, upstream.discover(self.entry, session))
        self.token.assert_called_once()
        self.assertIsNone(session.token)
        self.assertEqual(result['version'], '1.2.0')
        self.assertEqual(result['releaseId'], 37)
        self.assertEqual(result['url'], 'https://github.com/demo/colors/releases/tag/release%2Fv1.02')
        self.assertEqual(result['commit'], 'b'*40)
        self.assertEqual(result['assets'], [dict(id=40, name='theme.ZIP', size=224, digest='b'*64),
                                            dict(id=42, name='other.zip', size=260, digest='')])
        self.assertIsInstance(self.build.call_args.args[0], upstream.NoRedirect)
        second = self.open.call_args_list[1].args[0]
        self.assertEqual(second.full_url, 'https://api.github.com/repos/demo/colors/git/ref/tags/release%2Fv1.02')
        self.assertEqual(second.get_header('Authorization'), 'Bearer mock-token')

    def test_tokens_ignore_order_and_counts_but_bind_all_reviewed_fields(self):
        def token():
            return upstream.discover(self.entry)['token']
        before = token()
        self.row['assets'].reverse()
        self.row['assets'][2]['download_count'] = 34
        self.assertEqual(token(), before)
        for item, key, value in [(self.row, 'id', 51), (self.row, 'body', '新内容'), (self.row, 'name', '新标题'),
                                 (self.entry, 'id', 'new-id'), (self.entry, 'repo', 'new/name'),
                                 (self.ref['object'], 'sha', 'e'*40), (self.row['assets'][2], 'digest', 'sha256:'+'c'*64),
                                 (self.row['assets'][1], 'id', 99)]:
            with patch.dict(item, {key: value}):
                self.assertNotEqual(before, token())
        self.row['body'] = 'A'*4500
        long_token = token()
        self.row['body'] += 'B'
        self.assertNotEqual(long_token, token())
        self.assertLess(len(upstream.discover(self.entry)['description']), 4100)

    def test_normalization_rejects_ambiguous_or_test_builds(self):
        def number(tag):
            return upstream._number(tag, 'sea-mist', 'demo/colors')
        for tag in ('1.2.3', 'v1.2.3', 'release-v1.2.3', 'plugin-sea-mist-v1.2.3',
                    'colors-1.02.03', 'releases/V1_2_3', 'version1.2.3', 'v1.2.3+build.1'):
            self.assertEqual(number(tag), '1.2.3')
        self.assertEqual(number('1.2'), '1.2.0')
        for tag in ('rc1.2.3', 'release-beta-v2.0.0', 'v1.2.3-alpha', 'v1.2.3-rc1', '1.2.3+beta',
                    '2.0.1.2', 'v1.2-v2.3', 'unrelated-1.2.3', '2.0_1', '2026-10-29', '1'):
            with self.assertRaisesRegex(ValueError, '正式版本', msg=tag):
                number(tag)

    def test_old_draft_prerelease_and_missing_tag(self):
        for number in ('v1.0.0', '0.9'):
            self.row['tag_name'] = number
            self.assertIsNone(upstream.discover(self.entry))
        for attr in ('draft', 'prerelease'):
            with patch.dict(self.row, {attr: True}):
                with self.assertRaisesRegex(ValueError, '预发布'):
                    upstream.discover(self.entry)
        self.assertTrue(all(c.args[0].full_url.endswith('/latest') for c in self.open.call_args_list))
        self.row['tag_name'] = 'v2.0.0'
        with self.assertRaisesRegex(ValueError, '不一致'):
            upstream.discover(self.entry)

    def test_annotated_tag_chain_and_cycles(self):
        self.ref['object'] = dict(type='tag', sha='b'*40)
        def replies(last):
            return [Body(json.dumps(row).encode()) for row in (
                self.row, self.ref, dict(sha='b'*40, object=dict(type='tag', sha='c'*40)),
                dict(sha='c'*40, object=last))]
        self.open.side_effect = replies(dict(type='commit', sha='d'*40))
        self.assertEqual(upstream.discover(self.entry)['commit'], 'd'*40)
        self.assertTrue(self.open.call_args.args[0].full_url.endswith('/git/tags/'+'c'*40))
        self.open.side_effect = replies(self.ref['object'])
        with self.assertRaisesRegex(ValueError, '源码提交'):
            upstream.discover(self.entry)

    def test_voice_uses_highest_matching_stable_version_across_pages(self):
        entry = dict(id='sensevoice', repo='mofan6/Moect-Plugins', version='1.0.0', name='语音转文字')
        with self.assertRaises(ValueError):
            upstream.discover(dict(entry, repo='mofan6/Moect'))
        self.open.assert_not_called()
        tags = ['plugin-sensevoice-v1.2.3', 'v99.0.0', 'plugin-sensevoice-v1.10.0',
                'plugin-sensevoice-v2.0.1', 'plugin-sensevoice-v19.0.0', 'plugin-different-v3.0.0']
        rows = [dict(self.row, tag_name=t, prerelease=i == 3, draft=i == 4) for i, t in enumerate(tags)]
        self.ref['ref'] = 'refs/tags/' + tags[2]
        self.open.side_effect = [Body(json.dumps(data).encode()) for data in (rows[:4], rows[4:], self.ref)]
        with patch.object(upstream, '_PAGE_SIZE', 4):
            self.assertEqual(upstream.discover(entry)['version'], '1.10.0')
        self.assertTrue(self.open.call_args_list[1].args[0].full_url.endswith('page=2'))
        self.open.side_effect = [Body(json.dumps([rows[1]]).encode())]
        self.assertIsNone(upstream.discover(entry))

    def test_one_official_scan_separates_channels_and_ignores_unrelated_releases(self):
        repo = upstream.REPOSITORY
        voice = dict(id='sensevoice', repo=repo, version='1.0.0')
        sample = dict(id='sample-metrics', repo=repo, version='1.0.0')
        rows = [dict(self.row, tag_name=tag) for tag in [
            'plugin-sensevoice-v1.0.0', 'plugin-sample-metrics-v1.0.1', 'v90.1.1',
            'plugin-sample-metrics-v1.0.10', 'plugin-sample-metrics-v02.0.1', 'plugin-other-v2.0.0']]
        rows.append(dict(self.row, tag_name='plugin-sample-metrics-v2.0.0', prerelease=True))
        ref = dict(self.ref, ref='refs/tags/plugin-sample-metrics-v1.0.10')
        self.open.side_effect = [Body(json.dumps(obj).encode()) for obj in (rows[:4], rows[4:], ref)]
        with upstream.discovery_session() as session, patch.object(upstream, '_PAGE_SIZE', 4):
            self.assertIsNone(upstream.discover(voice, session))
            found = upstream.discover(sample, session)
            self.assertEqual(found['version'], '1.0.10')
            self.assertEqual(found['url'], 'https://github.com/mofan6/Moect-Plugins/releases/tag/plugin-sample-metrics-v1.0.10')
            self.assertEqual(self.open.call_count, 3)
            with self.assertRaises(ValueError):
                upstream.discover(dict(sample, repo='bad/Moect'), session)
            self.assertEqual(self.open.call_count, 3)
        # Each new check retries even if the preceding check failed.
        self.open.reset_mock()
        self.open.side_effect = [TimeoutError(), Body(b'[]')]
        with upstream.discovery_session() as session:
            for item in (sample, voice):
                with self.assertRaises(ValueError):
                    upstream.discover(item, session)
            self.assertEqual(self.open.call_count, 1)
        self.assertIsNone(upstream.discover(sample))
        self.assertEqual(self.open.call_count, 2)

    def test_a_broken_tag_is_isolated_by_registered_id(self):
        repo = upstream.REPOSITORY
        entry = dict(id='sample-metrics', repo=repo, version='1.0.0')
        tag = 'plugin-example-feature-v1.1.0'
        rows = [dict(self.row, tag_name='plugin-sample-metrics-v1.1.0', draft='false'),
                dict(self.row, tag_name=tag)]
        ref = dict(self.ref, ref='refs/tags/'+tag)
        self.open.side_effect = [Body(json.dumps(obj).encode()) for obj in (rows, ref)]
        with patch.dict(upstream.CATALOG, {'example-feature': {}}), upstream.discovery_session() as session:
            with self.assertRaises(ValueError):
                upstream.discover(entry, session)
            candidate = upstream.discover(dict(entry, id='example-feature'), session)
            self.assertEqual(candidate['version'], '1.1.0')
            self.assertEqual(self.open.call_count, 2)

    def test_retry_anonymous_and_reject_network_errors(self):
        self.open.side_effect = [HTTPError('', 401, 'mock-token', {}, None), Body(json.dumps(self.row).encode()),
                                 Body(json.dumps(self.ref).encode())]
        self.assertEqual(upstream.discover(self.entry)['version'], '1.2.0')
        self.assertIsNone(self.open.call_args.args[0].get_header('Authorization'))
        self.token.side_effect = ValueError()
        self.open.side_effect = HTTPError('', 404, 'mock-token', {}, None)
        with self.assertRaisesRegex(ValueError, '未找到') as result:
            upstream.discover(self.entry)
        self.assertNotIn('mock-token', str(result.exception))
        self.assertIsNone(self.open.call_args.args[0].get_header('Authorization'))
        for error in (TimeoutError(), Body(b'{}' + b' '*1024*1024), Body(b'bad json')):
            self.open.side_effect = [error]
            with self.assertRaises(ValueError):
                upstream.discover(self.entry)

    def test_reject_tampered_metadata(self):
        with self.assertRaises(ValueError):
            upstream.discover(dict(self.entry, repo='evil.org/../repo'))
        self.open.assert_not_called()
        for change in [dict(id=True), dict(size=0), dict(name='../outside.zip'), dict(state='starter'),
                       dict(digest='sha256:not-valid')]:
            with patch.dict(self.row['assets'][0], change):
                with self.assertRaises(ValueError):
                    upstream.discover(self.entry)


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()))/'plugin.zip'
        self.entry = dict(repo='demo/colors')
        self.data = b'example-archive'
        self.hash = hashlib.sha256(self.data).hexdigest()
        self.asset = dict(id=512, name='plugin.zip', size=len(self.data), digest=self.hash)
        self.build = self.enterContext(patch.object(upstream.urllib.request, 'build_opener'))
        self.open = self.build.return_value.open
        self.open.return_value = Body(self.data)
        self.token = self.enterContext(patch.object(upstream, '_git_token'))

    def test_public_only_no_overwrite(self):
        self.assertEqual(upstream.download_asset(self.entry, self.asset, self.path, 200), self.hash)
        self.assertEqual(self.path.read_bytes(), self.data)
        request = self.open.call_args.args[0]
        self.assertEqual(request.full_url, 'https://api.github.com/repos/demo/colors/releases/assets/512')
        self.assertIsNone(request.get_header('Authorization'))
        self.open.return_value = Body(b'changed')
        with self.assertRaises(ValueError):
            upstream.download_asset(self.entry, self.asset, self.path, 200)
        self.assertEqual(self.path.read_bytes(), self.data)
        self.token.assert_not_called()

    def test_asset_redirect_is_single_hop_https_and_has_no_auth(self):
        redirect = upstream._AssetRedirect().redirect_request
        req = Request('https://api.github.com/repos/demo/colors/releases/assets/512',
                      headers={'Authorization': 'mock-token'})
        target = 'https://release-assets.githubusercontent.com/asset.zip?signature=x'
        safe = redirect(req, None, 302, '', {}, target)
        self.assertIsNone(safe.get_header('Authorization'))
        for url in ('http://release-assets.githubusercontent.com/zip', 'https://objects.githubusercontent.com.evil.org/x',
                    'https://evil@objects.githubusercontent.com/file', 'https://127.0.0.1/file'):
            with self.assertRaises(ValueError):
                redirect(req, None, 302, '', {}, url)
        with self.assertRaises(ValueError):
            redirect(safe, None, 302, '', {}, target)

    def test_length_digest_and_deadline(self):
        with self.assertRaises(ValueError):
            upstream.download_asset(self.entry, self.asset, self.path, 3)
        with self.assertRaises(ValueError):
            upstream.download_asset(self.entry, dict(self.asset, size=None), self.path, 100)
        self.open.assert_not_called()
        for body in (b'', self.data[:-1], self.data+b'x', b'X'*len(self.data)):
            self.open.return_value = Body(body)
            with self.assertRaises(ValueError):
                upstream.download_asset(self.entry, self.asset, self.path, 100)
            self.assertFalse(self.path.exists())
        self.open.return_value = Body(self.data)
        with patch.object(upstream.time, 'monotonic', side_effect=[0, 60]):
            with self.assertRaisesRegex(ValueError, '超时'):
                upstream.download_asset(self.entry, self.asset, self.path, 100)
        self.assertFalse(self.path.exists())

    def test_source_is_pinned_and_bounded(self):
        release = dict(commit='a'*40, url='https://untrusted.example')
        self.open.return_value = Body(b'x'*(upstream.MAX_ZIP+1))
        with self.assertRaises(ValueError):
            upstream.download_source(self.entry, release, self.path, 1024*1024)
        self.assertFalse(self.path.exists())
        self.open.return_value = Body(self.data)
        self.assertEqual(upstream.download_source(self.entry, release, self.path, 200), self.hash)
        req = self.open.call_args.args[0]
        self.assertEqual(req.full_url, 'https://codeload.github.com/demo/colors/zip/' + 'a'*40)
        self.assertIsNone(req.get_header('Authorization'))
        self.assertIsInstance(self.build.call_args.args[0], upstream.NoRedirect)
