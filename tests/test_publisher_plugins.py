"""Complete author actions against temp signer, in-memory R2 and fake GitHub."""
import hashlib
import io
import json
import unittest
from unittest.mock import patch

from core import publisher_plugins as desk, plugin_submissions as inbox
from core.plugin_catalog import CATALOG_PATH
from core.plugin_registry import CATALOG, release_path
from core.publisher_service import PublisherService
from scripts import publish_community as community
from tests import test_publisher
from tests.test_publisher_official import register_metrics


class Body(io.BytesIO):
    status = 200


class PublisherPluginTests(unittest.TestCase):
    def setUp(self):
        test_publisher.PublisherTests.setUp(self)
        self.origin = {}
        self.enterContext(patch.object(desk, 'CloudflareR2', return_value=self))
        self.github = self.enterContext(patch.object(community, 'publish_plugin'))
        community.publish(self, self.public, self.key.export_key(format='PEM'), init=True)
        self.svc = PublisherService()
        self.addCleanup(self.svc.close)
        self.theme = dict(id='sea-mist', version='1.0.0', light='#226395', dark='#99caff',
                          description='深海与晴空的配色组合', type='theme', name='海雾')
        fields = ['配色主题', 'sea-mist', '1.0.0', 'https://github.com/demo/sea-mist',
                  'a'*40, 'MIT', 'Windows, macOS, Linux', '提供明暗两套配色', '无', '- [x] '+inbox.CONSENT]
        body = '\n\n'.join(f'### {k}\n\n{v}' for k, v in zip(inbox.FIELDS, fields))
        self.issue = dict(number=76, title='[插件] 海雾', state='open', user={'login':'demo'}, body=body)
        self.enterContext(patch.object(inbox, '_request', side_effect=lambda url, cap:
                                     [self.issue] if url.startswith('?') else self.issue))
        opener = self.enterContext(patch.object(community.urllib.request, 'build_opener'))
        opener.return_value.open.side_effect = lambda url, **kw: Body(
            json.dumps(self.theme).encode() if url.endswith('plugin.json') else b'MIT')
        snapshot = self.run_job('plugins_refresh')
        self.review = {k:snapshot['reviews'][0][k] for k in ('number', 'token')}

    def put(self, path, name, expected, index=False):
        raw = path.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), expected)
        self.origin[name] = raw

    def get(self, name, limit):
        return self.origin.get(name)

    def run_job(self, kind, fail=False, **payload):
        self.svc.start(dict(kind=kind, **payload))
        self.svc.pool.submit(lambda: None).result(timeout=5)
        state = self.svc.status()
        self.assertEqual(state['job']['status'], 'failed' if fail else 'done', state['job'])
        return state['plugins']

    def prepare(self):
        checked = self.run_job('plugin_review', **self.review)['checked']
        self.assertEqual(checked['licenseText'], 'MIT')
        return {k:checked[k] for k in ('number','token','sha256','revision')}

    def test_full_review_publish_withdraw_restore(self):
        proof = self.prepare()
        self.assertEqual(len(self.origin), 1)
        state = self.run_job('plugin_publish', **proof)
        self.assertEqual(state['reviews'][0]['status'], 'published')
        self.assertEqual(state['revision'], 2)
        self.assertEqual(state['entries'][0]['sha256'], proof['sha256'])
        key, spec, path, _ = self.github.call_args.args
        self.assertEqual((key, spec['name'], spec['filename'], spec['sha256']),
                         ('sea-mist', '海雾', 'Moect-sea-mist-1.0.0.zip', proof['sha256']))
        self.assertEqual(spec['filename'], path.name)
        self.assertEqual(state['history'][0]['commit'], 'a'*40)
        self.assertIsNone(state['checked'])
        self.run_job('plugin_publish', fail=True, **proof)
        version = dict(id='sea-mist', version='1.0.0')
        state = self.run_job('plugin_withdraw', **version, revision=2)
        self.assertTrue(state['entries'][0]['withdrawn'])
        self.run_job('plugin_restore', fail=True, **version, revision=2)
        name = next(n for n in self.origin if n != CATALOG_PATH)
        saved = self.origin.pop(name)
        self.run_job('plugin_restore', fail=True, **version, revision=3)
        self.origin[name] = saved
        state = self.run_job('plugin_restore', **version, revision=3)
        self.assertIsNone(self.github.call_args.args[2])
        self.assertFalse(state['entries'][0]['withdrawn'])
        self.assertEqual([e['revision'] for e in state['history']], [4,3,2])
        again = PublisherService()
        self.addCleanup(again.close)
        self.assertEqual(again.status()['plugins']['history'], state['history'])

    def test_official_operations_require_a_registered_id_and_isolate_other_channels(self):
        key, path = register_metrics(self)
        state = self.run_job('plugins_refresh')
        self.assertEqual([row['id'] for row in state['officials']], list(CATALOG))
        self.assertTrue(all(row['canPublish'] for row in state['officials']))
        github = self.enterContext(patch('core.publisher_official.publish_plugin'))
        backup = self.origin.copy()
        for params in ({}, {'id':'sea-mist'}, {'id':'unknown'}, {'id':'sensevoice'}):
            self.run_job('official_publish', fail=True, version='', sha256='', path=str(path), **params)
            self.assertEqual(self.origin, backup)
        github.assert_not_called()
        state = self.run_job('official_publish', id=key, version='', sha256='', path=str(path))
        versions = {row['id']:row for row in state['officials']}
        sample = versions[key]
        self.assertEqual(sample['version'], CATALOG[key]['version'])
        self.assertFalse(versions['sensevoice']['version'])
        confirm = dict(version=sample['version'], sha256=sample['sha256'])
        self.run_job('official_withdraw', id='sensevoice', fail=True, **confirm)
        self.run_job('plugin_withdraw', id=key, revision=1, version=sample['version'], fail=True)
        self.run_job('official_withdraw', id=key, **confirm)
        state = self.run_job('official_restore', id=key, **confirm)
        self.assertEqual([row['id'] for row in state['history']], [key]*3)
        self.assertEqual({row['id']:row for row in state['officials']}, versions)
        self.assertIn(release_path(key), self.origin)
        self.assertNotIn(release_path('sensevoice'), self.origin)
        self.assertEqual(self.origin[CATALOG_PATH], backup[CATALOG_PATH])
        self.assertEqual([call.args[0] for call in github.call_args_list], [key,key])

    def test_closed_changed_or_modified_package_never_publishes(self):
        proof = self.prepare()
        self.theme['dark'] = '#aabbcc'
        self.run_job('plugin_publish', fail=True, **proof)
        proof = self.prepare()
        self.issue['title'] += ' 已编辑'
        self.run_job('plugin_publish', fail=True, **proof)
        self.assertEqual(len(self.origin), 1)
        self.issue['state'] = 'closed'
        self.run_job('plugin_review', fail=True, **self.review)
        self.github.assert_not_called()

    def test_github_failure_and_stale_approval_do_not_list_package(self):
        proof = self.prepare()
        self.github.side_effect = ValueError('GitHub unavailable')
        self.run_job('plugin_publish', fail=True, **proof)
        self.assertEqual(len(self.origin), 1)
        self.github.assert_called_once()
        self.run_job('plugin_publish', fail=True, **dict(proof, revision=0))
        self.github.assert_called_once()

    def test_new_version_requires_fresh_manual_review(self):
        proof = self.prepare()
        self.run_job('plugin_publish', **proof)
        self.theme['version'] = '1.0.1'
        self.issue['body'] = self.issue['body'].replace('1.0.0', '1.0.1').replace('a'*40, 'b'*40)
        row = self.run_job('plugins_refresh')['reviews'][0]
        self.assertEqual(row['status'], 'pending')
        self.review['token'] = row['token']
        self.run_job('plugin_publish', fail=True, **dict(proof, revision=2, token=row['token']))
        self.github.assert_called_once()
        fresh = self.prepare()
        self.assertNotEqual(fresh['sha256'], proof['sha256'])
        state = self.run_job('plugin_publish', **fresh)
        self.assertEqual(state['entries'][0]['version'], '1.0.1')
        self.assertEqual(self.github.call_count, 2)

    def test_decisions_local_and_changes_require_new_review(self):
        before = self.origin.copy()
        self.run_job('plugin_decide', decision='rejected', **self.review)
        state = self.run_job('plugins_refresh')
        self.assertEqual(state['reviews'][0]['status'], 'rejected')
        self.run_job('plugin_review', fail=True, **self.review)
        self.run_job('plugin_decide', decision='pending', **self.review)
        self.prepare()
        self.issue['body'] += '修改'
        self.run_job('plugin_publish', fail=True, **self.review)
        self.assertEqual(before, self.origin)
