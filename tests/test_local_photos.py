"""Read only plain local images deliberately selected for a synthetic snapshot."""
import base64
import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from core.account_exporting import MomentResources
from core.exporting import export_session
from core.resources import ResourceStore
from PIL import Image
from core.service import Service, session_scope
from tests.test_resources import ASSETS, PNG, media_fixture
from tests.test_core import SESSION

DIGEST = hashlib.md5(PNG, usedforsecurity=False).hexdigest()


class PhotoTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch('core.media_codec.app_data_root', return_value=self.root/'state'))
        self.library = media_fixture(self.root)
        self.out = self.root/'out'
        self.out.mkdir()
        self.photos = self.root/'user photos'
        self.photos.mkdir()
        self.file = self.photos/'my private name.png'
        self.file.write_bytes(PNG)
        self.service = Service(ASSETS, self.root/'state')
        self.addCleanup(self.service.shutdown)
        self.service.library = self.service.config['library'] = self.library
        self.scope = session_scope(self.library)
        self.hints = {'main_hashes':[DIGEST], 'hashes':[DIGEST]}
        table = 'Msg_' + hashlib.md5(SESSION.encode()).hexdigest()
        with closing(sqlite3.connect(self.root/'db/message/message_0.db')) as db, db:
            db.execute(f'UPDATE "{table}" SET message_content=? WHERE local_id=15',
                       (f'<msg><img md5="{DIGEST}"/></msg>',))

    def match(self):
        self.service.match_photos(self.photos, self.scope)
        self.service.pool.shutdown(wait=True)
        job = self.service.state()['tasks'][0]
        self.assertEqual(job['status'], 'completed', job['detail'])
        self.assertNotIn(self.file.name, json.dumps(job))
        return job

    def hint(self, number=15):
        return dict(session=SESSION, scope=self.scope, shard=0, local_id=number, server_id=str(number))

    def preview(self):
        return self.service.preview_media(self.hint())

    def test_manual_link_works_for_resaved_photo_export_and_removal(self):
        Image.new('RGB', (6, 3), 'blue').save(self.file)
        self.match()
        payload = {**self.hint(), **self.preview()}
        self.assertNotIn('url', payload)
        self.service.set_photo(payload, self.file)
        shown = self.preview()
        self.assertTrue(shown['linked'])
        self.assertEqual(base64.b64decode(shown['url'].split(',')[1]), self.file.read_bytes())
        self.assertIn('手动选择', shown['notice'])
        self.assertNotIn(self.file.name, json.dumps(self.service.config))
        with self.service.read_archive() as archive:
            export = export_session(archive, archive.sessions()[0], {'format':'html'}, self.out, ASSETS,
                                    lambda n:None, lambda:None)
        folder = Path(export['path']).parent
        data = (folder/'c000001.js').read_text(encoding='utf-8')
        rows = json.loads(data.removeprefix('window.__wxChunk=').removesuffix(';'))
        by_id = {str(row['server_id']):row for row in rows}
        resource = by_id['15']['resources'][0]
        self.assertEqual(resource['quality'], 'user_selected')
        self.assertIn('手动选择', by_id['15']['resource_notice'])
        self.assertEqual((folder/resource['path']).read_bytes(), self.file.read_bytes())
        self.assertNotIn(self.file.name, data)
        self.assertEqual(by_id['10']['resources'][0]['quality'], 'original')
        self.service.call('unlink_photo', payload)
        self.assertNotIn('url', self.preview())
        self.assertTrue(self.file.exists())
        self.assertFalse(list((self.root/'state'/'previews').rglob('*.png')))

    def test_missing_replaced_and_invalid_files_do_not_silently_substitute(self):
        payload = {**self.hint(), **self.preview()}
        self.service.set_photo(payload, self.file)
        self.assertIn('url', self.preview())
        Image.new('RGB', (1, 5), 'red').save(self.file)
        self.assertNotIn('url', self.preview())
        self.assertTrue(self.preview()['linked'])
        self.service.set_photo(payload, self.file)
        self.assertIn('url', self.preview())
        self.file.write_bytes(b'invalid')
        with self.assertRaises(ValueError):
            self.service.set_photo(payload, self.file)
        self.file.unlink()
        self.assertNotIn('url', self.preview())

    def test_binding_requires_same_message_and_connection(self):
        payload = {**self.hint(), **self.preview()}
        for update in ({'scope':'wrong'}, {'server_id':'12'}, self.hint(10), self.hint(14), {'photo_id':'wrong'}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.service.set_photo({**payload, **update}, self.file)
        normal = self.service.preview_media(self.hint(10))
        self.assertIn('url', normal)
        self.assertNotIn('photo_id', normal)
        self.service.set_photo(payload, self.file)
        self.service.demo()
        self.service.return_from_demo()
        self.assertNotIn('url', self.preview())
        with self.assertRaises(ValueError):
            self.service.set_photo(payload, self.file)

    def test_thumbnail_then_manual_image_then_original_on_same_message(self):
        thumbnail = self.root/'example_t.png'
        thumbnail.write_bytes(PNG)
        original = self.root/'full.png'
        Image.new('RGB', (4, 4), 'red').save(original)
        Image.new('RGB', (4, 4), 'blue').save(self.file)
        with patch.object(ResourceStore, '_candidates', return_value=[thumbnail]):
            shown = self.preview()
            self.assertIn('缩略图', shown['notice'])
            self.service.set_photo({**self.hint(), **shown}, self.file)
            self.assertEqual(base64.b64decode(self.preview()['url'].split(',')[1]), self.file.read_bytes())
        with patch.object(ResourceStore, '_candidates', return_value=[original]):
            shown = self.preview()
            self.assertNotIn('photo_id', shown)
            self.assertEqual(base64.b64decode(shown['url'].split(',')[1]), original.read_bytes())
            with self.service.read_archive() as archive, closing(ResourceStore(archive.data,SESSION,self.out,remote_media=False)) as store:
                message = next(m for m in archive.messages(SESSION) if str(m['server_id']) == '15')
                row = store.enrich(message)
                self.assertNotIn('resource_notice',row)
                self.assertEqual((self.out/row['resources'][0]['path']).read_bytes(), original.read_bytes())

    def test_deleted_duplicate_does_not_hide_an_identical_copy(self):
        second = self.photos/'副本 # 50%.PNG'
        second.write_bytes(PNG)
        self.assertEqual(self.match()['count'], 1)
        first, remaining = self.service._local_photos.originals[DIGEST]
        first.unlink()
        self.assertEqual(base64.b64decode(self.preview()['url'].split(',')[1]), PNG)
        with self.service.read_archive() as archive, closing(ResourceStore(archive.data, SESSION, self.out, remote_media=False)) as store:
            photo = store.local_photo(self.hints)
            self.assertEqual((self.out/photo['path']).read_bytes(), PNG)
            remaining.write_bytes(PNG + b'changed')
            self.assertIsNone(store.local_photo(self.hints))

    def test_cached_photo_removed_between_lookup_and_open_can_be_retried(self):
        first = self.service.preview_media(self.hint(10))
        metadata, = (self.root/'state'/'previews').rglob('preview.json')
        cached = metadata.parent/json.loads(metadata.read_text(encoding='utf-8'))['path']
        original_open = Path.open

        def removed_on_open(path, *args, **kwargs):
            if path == cached:
                path.unlink()
            return original_open(path, *args, **kwargs)

        with patch.object(Path, 'open', removed_on_open):
            result = self.service.preview_media(self.hint(10))
        self.assertNotIn('url', result)
        self.assertIn('重试', result['notice'])
        self.assertEqual(self.service.preview_media(self.hint(10))['url'], first['url'])

    def test_cache_or_file_changes_after_batch_preview(self):
        self.match()
        self.assertIn('url', self.preview())
        self.file.unlink()
        self.assertNotIn('url', self.preview())
        original = self.service.preview_media(self.hint(10))
        self.assertIn('url', original)
        cached = next((self.root/'state'/'previews').rglob('preview.json'))
        (cached.parent/json.loads(cached.read_text(encoding='utf-8'))['path']).unlink()
        self.assertEqual(self.service.preview_media(self.hint(10))['url'], original['url'])

    def test_photo_used_for_preview_and_export_without_filename_matching(self):
        self.assertNotIn('url', self.preview())
        (self.photos/'another name.png').write_bytes(PNG)
        (self.photos/'junk.jpg').write_bytes(b'bad image')
        self.assertEqual(self.match()['count'], 1)
        result = self.preview()
        self.assertEqual(base64.b64decode(result['url'].split(',')[1]), PNG)
        with self.service.read_archive() as archive:
            msg = next(m for m in archive.messages(SESSION) if str(m['server_id']) == '15')
            with closing(ResourceStore(archive.data, SESSION, self.out, remote_media=False)) as store:
                output = store.enrich(msg)
            full = output['resources'][0]
            self.assertEqual((full['status'], full['role']), ('available','main'))
            self.assertEqual((self.out/full['path']).read_bytes(), PNG)
            self.assertNotIn(self.file.name, (self.out/'resource-report.jsonl').read_text(encoding='utf-8'))

    def test_photo_matching_only_for_current_account_exports_with_encrypted_resources(self):
        task = dict(kind='export', id='x', status='completed', resource_summary={'encrypted':1},
                    session_scope=self.scope)
        for category in ('sessions', 'moments'):
            public = self.service.public_task(dict(task, category=category))
            self.assertTrue(public['can_match_photos'])
            self.assertNotIn('session_scope', public)
        for update in ({'session_scope':'different'}, {'session_scope':None}, {'status':'failed'},
                       {'status':'running'}, {'kind':'connect'}, {'category':'stickers'}, {'category':'favorites'},
                       {'demo':True}, {'resource_summary':None}, {'resource_summary':{'missing':1}},
                       {'resource_summary':{'encrypted':0}}, {'resource_summary':{'encrypted':'1'}}):
            with self.subTest(update=update):
                self.assertNotIn('can_match_photos', self.service.public_task({**task, **update}))
        self.service.logout()
        self.assertNotIn('can_match_photos', self.service.public_task(task))

    def test_manual_links_do_not_override_image_exclusions_or_forwarded_items(self):
        self.service.set_photo({**self.hint(), **self.preview()}, self.file)
        with self.service.read_archive() as archive:
            msg = next(m for m in archive.messages(SESSION) if str(m['server_id']) == '15')
            with closing(ResourceStore(archive.data,SESSION,self.out,remote_media=False,
                                       options={'skipDownloadResourceTypes':['image']})) as store:
                self.assertEqual(store.enrich(msg)['resources'], [])
            with closing(ResourceStore(archive.data,SESSION,self.out,remote_media=False)) as store:
                self.assertEqual(store.enrich(msg, depth=1)['resources'], [])
                self.assertEqual(store.enrich({**msg, 'local_id':16})['resources'], [])

    def test_photo_directory_cancellation_and_stale_jobs(self):
        with patch.object(self.service.pool, 'submit') as submit:
            self.service.match_photos(self.photos, self.scope)
        run, job, work = submit.call_args.args
        self.service.logout()
        run(job, work)
        self.assertEqual(job['status'], 'cancelled')
        self.assertIsNone(self.service._local_photos)

    def test_mutation_and_thumbnail_only_hints_never_match(self):
        self.match()
        with self.service.read_archive() as archive, closing(ResourceStore(archive.data,SESSION,self.out,remote_media=False)) as store:
            self.assertIsNone(store.local_photo({'thumbnail_hashes':[DIGEST], 'hashes':[DIGEST]}))
            self.file.write_bytes(PNG + b'changed')
            self.assertIsNone(store.local_photo(self.hints))
        self.assertNotIn('url', self.preview())

    def test_moments_uses_verified_photo_instead_of_a_cached_thumbnail(self):
        self.match()
        item = {'kind':'image', '_media':self.hints}
        cache=self.root/'cached'
        cache.mkdir()
        (cache/'thumb.png').write_bytes(PNG)
        with self.service.read_archive() as archive, closing(ResourceStore(archive.data,'',self.out,remote_media=False)) as store:
            resolver = MomentResources(store)
            resolver.cache=cache
            resolver.cached={resolver.media_key(item):{'kind':'image','status':'thumbnail','resources':[
                {'kind':'image','role':'thumbnail','path':'thumb.png'}]}}
            result = resolver.resolve(item,True,False)
            self.assertEqual(result['status'],'available')
            self.assertEqual(result['resources'][0]['role'],'main')

    def test_no_matching_across_roots_or_after_signout(self):
        with self.assertRaises(ValueError):
            self.service.match_photos(self.photos, 'wrong')
        self.match()
        other = self.root/'other'
        other.mkdir()
        with closing(self.service.archive(media_fixture(other))) as archive:
            self.assertFalse(getattr(archive.data,'local_photos', None))
        self.service.logout()
        with closing(self.service.archive(self.library)) as archive:
            self.assertFalse(getattr(archive.data,'local_photos', None))
