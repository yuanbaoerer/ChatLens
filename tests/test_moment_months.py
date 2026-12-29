"""Local Moments fixtures only. The monthly view must not export or fetch extra media."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

from core.service import Service
from tests.test_core import USER, fixture
from tests.test_resources import ASSETS
from wx4 import WECHAT_TIME_ZONE


class MomentMonthTests(unittest.TestCase):
    def setUp(self):
        self.root = root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('core.media_codec.app_data_root', return_value=root/'cache'))
        self.enterContext(patch('core.resources.ResourceStore._download', side_effect=AssertionError('local only')))
        self.library = fixture(root/'db', count=0)
        self.library['account_dir'] = str(root/'account')
        self.db = root/'db/sns/sns.db'
        self.db.parent.mkdir()
        cache = root/'account/cache/2026-08/Sns/Img'
        cache.mkdir(parents=True)
        for token, edge in [('a',700),('b',699),('c',900)]:
            Image.new('RGB',(90,edge)).save(cache/(token*32), format='PNG')
        stamp = int(datetime(2026, 12, 1, tzinfo=WECHAT_TIME_ZONE).timestamp())
        def photo(main, thumb='', kind=2):
            return (f'<media><type>{kind}</type><url md5="{main*32}">https://example.qpic.cn/{main}</url>'
                    f'<thumb md5="{thumb*32}"/></media>')
        media = photo('a','c') + photo('b') + photo('d','c') + photo('e') + photo('f','c',6)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('CREATE TABLE SnsTimeLine(tid INTEGER,user_name TEXT,content TEXT)')
            for tid, author, when, photos in [(1, USER, stamp-1, media), (2, USER, stamp, photo('a')),
                                              (3, 'friend', stamp, photo('e')), (4, USER, 0, photo('a'))]:
                xml = (f'<TimelineObject><id>{tid}</id><username>{author}</username><createTime>{when}</createTime>'
                       f'<ContentObject><type>1</type><mediaList>{photos}</mediaList></ContentObject></TimelineObject>')
                db.execute('INSERT INTO SnsTimeLine VALUES (?,?,?)', (tid, author, xml))
        self.service = Service(ASSETS, root/'state')
        self.addCleanup(self.service.shutdown)
        self.service.library = self.service.config['library'] = self.library
        self.service.config['export_dir'] = str(root/'exports')
        self.expected = [dict(month='2026-12', hd=1, thumbnail=0, missing=0),
                         dict(month='2026-11', hd=1, thumbnail=2, missing=1),
                         dict(month='未知月份', hd=1, thumbnail=0, missing=0)]

    def export(self, **options):
        job = self.service.export_account(dict(kind='moments', scope='self', **options))['job']
        self.service.pool.shutdown(wait=True)
        task = self.service.state()['tasks'][0]
        self.assertEqual((task['id'],task['status']), (job,'completed'), task['detail'])
        self.assertNotIn('moment_months', task)
        return task

    def months(self, task):
        return self.service.call('task_moment_months', {'id':task['id']})

    def test_old_preferences_and_requests_cannot_enable_network_access(self):
        self.service.config['moments_download_images'] = True
        self.assertNotIn('moments_download_images', self.service.state())
        with patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('local only')) as network:
            task = self.export(archiveZip=False, downloadImages=True)
        network.assert_not_called()
        self.assertEqual(self.months(task), self.expected)

    def test_zip_parallel_months_ignore_covers_and_count_each_slot_once(self):
        with patch('core.account_exporting.export_worker_limit', return_value=3):
            task = self.export(archiveZip=True)
        self.assertTrue(task['has_moment_months'])
        self.assertEqual(self.months(task), self.expected)
        with ZipFile(self.service.task_file(task['id'])) as z:
            data = json.loads(z.read('data.json'))
            self.assertNotIn('moment_months', data)
            self.assertNotIn('"_hd"', json.dumps(data))
            self.assertEqual(len(data['items']), 3)
        self.service.delete_task(task['id'])
        with self.assertRaises(ValueError):
            self.months(task)

    def test_legacy_cache_uses_post_kind_and_survives_restart(self):
        from core.account_assets import MomentsCatalog
        from core.account_exporting import MomentResources
        preview = self.root/'db/preview'
        preview.mkdir()
        Image.new('RGB',(700,90)).save(preview/'full.png')
        posts = list(MomentsCatalog(self.library, USER).posts())
        post = next(p for p in posts if p['id'] == '2')
        key = MomentResources.media_key(post['media'][0])
        (preview/'media.json').write_text(json.dumps({key:{'resources':[{'kind':'image','path':'full.png'}]}}))
        task = self.export(archiveZip=False, start='2026-12-01')
        self.service.shutdown()
        restored = Service(ASSETS, self.root/'state')
        self.addCleanup(restored.shutdown)
        self.assertTrue(restored.state()['tasks'][0]['has_moment_months'])
        self.assertEqual(restored.call('task_moment_months', {'id':task['id']}), self.expected[:1])

    def test_disabled_images_dont_become_missing(self):
        task = self.export(archiveZip=False, includeImages=False)
        self.assertNotIn('has_moment_months', task)
        self.assertEqual(self.months(task), [])

    def test_serial_respects_date_range(self):
        with patch('core.account_exporting.export_worker_limit', return_value=1):
            task = self.export(archiveZip=False, start='2026-12-01', end='2026-12-01')
        self.assertEqual(self.months(task), self.expected[:1])

    def refresh(self, **filters):
        from shutil import copy2
        (self.root/'keys.json').write_text('{}')
        def copy_fixture(keys, source, destination, **kwargs):
            target = Path(destination)/'sns/sns.db'
            target.parent.mkdir(parents=True)
            copy2(self.db, target)
            return {'ok':['sns/sns.db'], 'failed':[]}
        with patch('wx4.key.load_keys',return_value={'sns/sns.db':{}}), patch('wx4.decrypt.decrypt_all',side_effect=copy_fixture):
            job = self.service.refresh_assets(dict(kind='moments', **filters))['job']
            self.service.pool.submit(lambda:None).result(timeout=15)
        task = self.service.state()['tasks'][0]
        self.assertEqual((task['id'],task['status']), (job,'completed'), task['detail'])
        return task

    def test_refresh_is_lazy_read_only_and_keeps_completed_counts(self):
        with patch('core.account_exporting.MomentResources.resolve',side_effect=AssertionError('eager scan')):
            first = self.refresh(scope='timeline', start='2026-12-01')
        self.assertTrue(first['has_moment_months'])
        self.assertNotIn('moment_filter', first)
        rows = [dict(month='2026-12', hd=1, thumbnail=0, missing=1)]
        self.assertEqual(self.months(first), rows)
        self.assertFalse((Path(self.service.library['assets_root'])/'resources').exists())
        self.assertFalse((Path(self.service.library['assets_root'])/'resource-report.jsonl').exists())
        pending = self.refresh(scope='account', authorId='friend')
        latest = self.refresh(scope='self')
        with self.assertRaises(ValueError):
            self.months(pending)
        self.assertNotIn('has_moment_months', self.service.state()['tasks'][1])
        self.assertEqual(self.months(latest), self.expected)
        with patch('core.account_exporting.MomentResources.resolve',side_effect=AssertionError('rescanned')):
            self.assertEqual(self.months(first), rows)
        self.assertFalse((self.root/'exports').exists())
