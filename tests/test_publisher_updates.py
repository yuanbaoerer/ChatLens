"""A simulated publisher, two GitHub releases and a real client on a temporary R2."""
import hashlib
import io
import json
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from core import plugin_spec, publisher_upstream as upstream, publisher_official as official
from core.online_protocol import sign_feed
from core.plugin_catalog import CATALOG_PATH
from core.plugin_registry import CATALOG, release_path, release_tag, package_filename
from core.publisher_service import PublisherService
from core.service import Service
from tests import test_publisher_plugins as fixtures
from tests.test_community_plugins import Response
from tests.test_publisher_official import register_metrics


class Updates(unittest.TestCase):
    put = fixtures.PublisherPluginTests.put
    get = fixtures.PublisherPluginTests.get
    run_job = fixtures.PublisherPluginTests.run_job
    prepare = fixtures.PublisherPluginTests.prepare

    def setUp(self):
        fixtures.PublisherPluginTests.setUp(self)
        self.run_job('plugin_publish', **self.prepare())
        self.previous = self.origin.copy()
        self.github.reset_mock()
        self.theme['version'] = '1.1.0'
        self.candidate = dict(version='1.1.0', tag='release-v1.1', author='demo', description='公开更新',
                              commit='b'*40, token='c'*64, assets=[])
        self.fetch = self.enterContext(patch.object(upstream, 'discover', return_value=self.candidate))
        self.enterContext(patch.object(upstream, 'discovery_session'))
        self.src = self.enterContext(patch.object(upstream, 'download_source', side_effect=self.source_zip))

    def source_zip(self, entry, release, target, limit):
        with zipfile.ZipFile(target, 'w') as z:
            prefix = 'repo-name-with-a-long-wrapper-' + 'c'*40 + '/'
            z.writestr(prefix, b'')
            z.writestr(prefix+'plugin.json', json.dumps(self.theme).encode())
            z.writestr(prefix+'LICENSE', b'MIT')

    def scan(self, **kw):
        state = self.run_job('plugin_updates', **kw)
        row, = [r for r in state['reviews'] if r.get('releaseUrl')]
        self.review = {k:row[k] for k in ('number','token')}
        return row

    def test_actual_client_updates_in_place_from_signed_catalog(self):
        svc = Service(Path('ui').resolve(),self.root/'user')
        self.addCleanup(svc.shutdown)
        svc.online.config['public_key'] = self.public
        received = []
        def read(url, cap=None):
            received.append(url)
            return self.origin[urlsplit(url).path[1:]]
        self.enterContext(patch.object(svc.online,'_bytes',side_effect=read))
        self.enterContext(patch.object(svc.online,'_opener')).return_value.open.side_effect = (
            lambda req, **kw: Response(read(req.full_url)))
        def step(action, **kw):
            if action=='startup':
                svc.plugins.start()
            else:
                svc.call('plugin_'+action,dict(id='sea-mist',**kw))
            until = time.monotonic()+4
            while svc.plugins.pending or svc.plugins.operation:
                self.assertLess(time.monotonic(),until)
                time.sleep(.01)
            item, = [x for x in svc.plugins.snapshot() if x['id']=='sea-mist']
            self.assertNotEqual(item['phase'],'error',item)
            return item
        step('startup')
        self.assertEqual(step('install')['version'],'1.0.0')
        r = self.scan(auto=True)
        self.assertEqual(r['status'],'pending')
        self.assertEqual(r['releaseUrl'],'https://github.com/demo/sea-mist/releases/tag/release-v1.1')
        self.run_job('plugin_updates',auto=True)
        self.fetch.assert_called_once()
        self.src.assert_not_called()
        self.assertEqual(r, self.scan(id='sea-mist'))
        self.assertEqual(r,self.scan())
        self.assertEqual(self.origin,self.previous)
        self.assertFalse(step('check')['updateVersion'])
        proof = self.prepare()
        self.assertEqual(self.origin,self.previous)
        self.github.assert_not_called()
        state = self.run_job('plugin_publish',**proof)
        self.assertEqual(state['revision'],3)
        self.assertEqual(len(state['entries']),1)
        self.assertEqual(state['history'][0]['releaseUrl'],r['releaseUrl'])
        self.assertFalse(any(row.get('releaseUrl') and row['status']=='pending' for row in state['reviews']))
        offered=step('check')
        self.assertEqual((offered['version'],offered['updateVersion'],offered['releaseUrl']),
                         ('1.0.0','1.1.0',r['releaseUrl']))
        updated=step('update',version='1.1.0')
        self.assertTrue(updated['enabled'])
        self.assertEqual(updated['version'],'1.1.0')
        self.assertFalse(updated['updateVersion'])
        self.assertTrue(all(urlsplit(url).hostname=='updates.motanseat.asia' for url in received))
        self.run_job('plugin_publish',fail=True,**proof)

    def test_issue_and_release_share_one_review_and_detect_retag(self):
        self.issue['body']=self.issue['body'].replace('1.0.0','1.1.0').replace('a'*40,'b'*40)
        self.run_job('plugins_refresh')
        row = self.scan()
        self.assertEqual(row['number'],76)
        self.assertEqual(len(self.svc.status()['plugins']['reviews']),1)
        proof = self.prepare()
        self.candidate.update(commit='d'*40,token='e'*64)
        self.run_job('plugin_publish',fail=True,**proof)
        self.assertEqual(self.origin,self.previous)
        self.github.assert_not_called()

    def test_rejected_update_survives_restart_offline_and_renews_only_on_change(self):
        row=self.scan()
        self.run_job('plugin_decide',decision='rejected',**self.review)
        self.assertEqual(self.scan()['status'],'rejected')
        self.svc=PublisherService()
        self.addCleanup(self.svc.close)
        self.fetch.side_effect=ValueError('未能连接')
        state=self.run_job('plugin_updates')
        self.assertTrue(state['updateError'])
        self.assertEqual(state['reviews'][0]['status'],'rejected')
        self.fetch.side_effect=None
        self.candidate.update(version='1.1.1',token='d'*64,commit='f'*40)
        self.assertEqual(self.scan()['status'],'pending')
        self.assertNotEqual(row['token'],self.review['token'])
        self.assertEqual(self.origin,self.previous)

    def test_withdrawn_source_does_not_run_or_remain_pending(self):
        self.scan()
        self.run_job('plugin_withdraw',revision=2,id='sea-mist',version='1.0.0')
        self.fetch.reset_mock()
        state=self.run_job('plugin_updates')
        self.assertFalse(any(x.get('releaseUrl') for x in state['reviews']))
        self.run_job('plugin_updates',id='sea-mist',fail=True)
        self.fetch.assert_not_called()

    def test_invalid_version_or_id_and_mismatched_download_block_publish(self):
        self.scan()
        for k,v in [('id','new-theme'),('version','1.9.9')]:
            with patch.dict(self.theme,{k:v}):
                self.run_job('plugin_review',fail=True,**self.review)
        def changed(*args):
            with patch.dict(self.theme,light='#000000'):
                self.source_zip(*args)
        self.src.side_effect=changed
        self.run_job('plugin_review',fail=True,**self.review)
        self.src.side_effect=self.source_zip
        proof=self.prepare()
        self.src.side_effect=changed
        self.run_job('plugin_publish',fail=True,**proof)
        self.assertEqual(self.origin,self.previous)
        self.github.assert_not_called()

    def seed_channel(self, key):
        payload = dict(schema='moect-plugin-v1', id=key, package=official.release_package(CATALOG[key]))
        self.origin[release_path(key)] = json.dumps(sign_feed(payload, self.key.export_key(format='PEM'))).encode()

    def test_partial_failure_blocks_only_that_plugin_and_preserves_previous_version(self):
        self.seed_channel('sensevoice')
        key, _ = register_metrics(self)
        self.seed_channel(key)
        self.run_job('plugins_refresh')
        voice = release_path('sensevoice')
        old = self.origin[voice]
        self.origin[voice] = b'{}'
        self.fetch.side_effect = lambda item, *_: dict(
            self.candidate, tag=release_tag(item['id'], '1.1.0')) if item['id'] in CATALOG else None
        state = self.run_job('plugin_updates')
        officials = {item['id']:item for item in state['officials']}
        self.assertEqual(officials['sensevoice']['version'], CATALOG['sensevoice']['version'])
        self.assertTrue(officials['sensevoice']['error'])
        self.assertFalse(officials[key].get('error'))
        self.assertEqual({c.args[0]['id'] for c in self.fetch.call_args_list}, {key, 'sea-mist'})
        self.run_job('official_withdraw', fail=True, id='sensevoice', version=CATALOG['sensevoice']['version'],
                     sha256=CATALOG['sensevoice']['sha256'])
        self.origin[voice] = old
        state = self.run_job('plugin_updates', id='sensevoice')
        self.assertFalse(any(item.get('error') for item in state['officials']))
        rows = {r['id']:r for r in state['reviews'] if r['type']=='runtime'}
        self.assertEqual(set(rows), {'sensevoice', key})
        # Even coinciding upstream tokens must not bind another plugin's decision.
        state = self.run_job('plugin_decide', number=rows['sensevoice']['number'],
                             token=rows['sensevoice']['token'], decision='rejected')
        state = self.run_job('plugins_refresh')
        statuses = {r['id']:r['status'] for r in state['reviews'] if r['type']=='runtime'}
        self.assertEqual(statuses, {'sensevoice':'rejected', key:'pending'})

    def test_retired_channel_cannot_reappear_from_cache_or_history(self):
        key, path = register_metrics(self)
        self.seed_channel(key)
        self.candidate['tag'] = release_tag(key, self.candidate['version'])
        self.scan(id=key)
        self.run_job('plugin_decide', decision='rejected', **self.review)
        self.assertIn(key, self.svc.plugins.updates)
        previous = self.origin.copy()
        confirm = dict(id=key, version=CATALOG[key]['version'], sha256=CATALOG[key]['sha256'])
        remaining = {k:v for k,v in CATALOG.items() if k != key}
        with patch.dict(CATALOG, remaining, clear=True), patch.object(plugin_spec, 'RESERVED', plugin_spec.RESERVED | {key}):
            self.svc = PublisherService()
            self.addCleanup(self.svc.close)
            self.fetch.reset_mock()
            state = self.run_job('plugins_refresh')
            self.assertIn(key, [row['id'] for row in state['history']])
            for group in ('officials','reviews','entries'):
                self.assertNotIn(key, [row['id'] for row in state[group]])
            self.run_job('plugin_review', fail=True, **self.review)
            self.run_job('plugin_updates', id=key, fail=True)
            self.run_job('official_restore', fail=True, **confirm)
            self.run_job('official_publish', fail=True, path=str(path), **confirm)
            self.fetch.assert_not_called()
            self.run_job('plugin_updates')
            self.assertNotIn(key, self.svc.plugins.updates)
            self.assertEqual(self.origin, previous)
            with self.assertRaises(ValueError):
                plugin_spec.validate_id(key)

    def test_second_update_rechecks_id_and_never_changes_a_different_channel(self):
        key, path = register_metrics(self)
        self.seed_channel('sensevoice')
        self.seed_channel(key)
        buffers = {}
        plugin = dict(id=key, version='1.1.0', name=CATALOG[key]['name'], compatibility=CATALOG[key]['compatibility'])
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                buffers[name] = archive.read(name)
        buffers['plugin.json'] = json.dumps(plugin).encode()
        buffers['worker.py'] = b'# fixture only'
        bundle = io.BytesIO()
        with zipfile.ZipFile(bundle, 'w') as out:
            for name, data in buffers.items():
                out.writestr(name, data)
        blob = bundle.getvalue()
        sha = hashlib.sha256(blob).hexdigest()
        self.candidate.update(tag=release_tag(key,'1.1.0'), assets=[
            dict(id=12, name=package_filename(key,'1.1.0'), digest=sha, size=len(blob))])
        self.enterContext(patch.object(upstream, 'download_asset', side_effect=lambda e,a,p,l:p.write_bytes(blob)))
        github = self.enterContext(patch.object(official,'publish_plugin'))
        previous = self.origin.copy()
        update = self.scan(id=key)
        self.assertEqual(update['number'], 'release:'+key)
        self.assertEqual(update['type'], 'runtime')
        info = self.run_job('plugin_review', **self.review)['checked']
        self.assertEqual(info['id'], key)
        proof = {k:info[k] for k in ('number','token','sha256','revision')}
        self.run_job('plugin_publish', fail=True, **dict(proof, number='release:sensevoice'))
        self.assertEqual(previous, self.origin)
        github.assert_not_called()
        state = self.run_job('plugin_publish', **proof)
        self.assertEqual(state['history'][0]['id'], key)
        self.assertEqual(state['history'][0]['releaseUrl'], update['releaseUrl'])
        self.assertEqual(official.read_official(self,self.public,key)['version'], '1.1.0')
        self.assertEqual(self.origin[release_path('sensevoice')], previous[release_path('sensevoice')])
        self.assertEqual(self.origin[CATALOG_PATH], previous[CATALOG_PATH])
        self.assertEqual(github.call_args.args[0], key)
        self.assertIsNone(github.call_args.args[2])

    def test_only_verified_moect_runtime_can_advance_separate_channel(self):
        voice='sensevoice'
        raw={'plugin.json':b'{"id":"sensevoice","version":"1.1.0"}','worker.py':b'# fixture'}
        buffer=io.BytesIO()
        with zipfile.ZipFile(buffer,'w') as z:
            for k,v in raw.items():
                z.writestr(k,v)
        blob=buffer.getvalue()
        file_map={k:(len(v),hashlib.sha256(v).hexdigest()) for k,v in raw.items()}
        self.enterContext(patch.dict(CATALOG[voice],files=file_map))
        self.seed_channel(voice)
        gh=self.enterContext(patch.object(official,'publish_plugin'))
        asset=dict(id=17,name='Moect-SenseVoice-1.1.0.zip',digest=hashlib.sha256(blob).hexdigest(),size=len(blob))
        self.candidate.update(tag='plugin-sensevoice-v1.1.0',assets=[asset])
        download=self.enterContext(patch.object(upstream,'download_asset',side_effect=lambda e,a,p,l:p.write_bytes(blob)))
        self.assertEqual(self.scan(id=voice)['type'],'runtime')
        download.assert_not_called()
        info=self.run_job('plugin_review',**self.review)['checked']
        self.assertEqual(info['sha256'],asset['digest'])
        state=self.run_job('plugin_publish',**{k:info[k] for k in ('number','token','sha256','revision')})
        self.assertEqual(next(x['version'] for x in state['officials'] if x['id']==voice),'1.1.0')
        self.assertEqual(official.read_official(self,self.public,voice)['version'],'1.1.0')
        self.assertEqual(self.previous[CATALOG_PATH],self.origin[CATALOG_PATH])
        self.assertFalse(any(r.get('releaseUrl') for r in state['reviews']))
        self.assertIsNone(gh.call_args.args[2])
        download.assert_called_once()
