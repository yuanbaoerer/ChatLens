"""Synthetic direct, cached and nested voice favorites, without a real account."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch
from xml.sax.saxutils import escape

import pysilk

from core.data import Archive
from core.favorites import FavoriteResources, export_favorites
from core.service import Service
from tests.test_resources import ASSETS, media_fixture


class FavoriteVoiceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch('core.media_codec.app_data_root', return_value=self.root/'profile'))
        self.library = media_fixture(self.root)
        self.archive = self.enterContext(closing(Archive(self.library)))
        self.db = Path(self.library['root'])
        self.blob = pysilk.encode(bytes(9600), sample_rate=24000)
        damaged = b'\x02#!SILK_V3\xff\x7f'
        cache = Path(self.library['account_dir'])/'business/favorite/data'
        cache.mkdir(parents=True)
        (cache/'voice').write_bytes(self.blob)
        (cache/'broken').write_bytes(damaged)
        with closing(sqlite3.connect(self.db/'message/media_0.db')) as con, con:
            con.execute('CREATE TABLE VoiceInfo(svr_id INTEGER,create_time INTEGER,voice_data BLOB)')
            con.executemany('INSERT INTO VoiceInfo VALUES (?,1,?)', [(11,self.blob), (12,damaged)])
        def voice(data=b'', server='', extra=''):
            md5 = hashlib.md5(data).hexdigest() if data else ''
            return (f'<dataitem datatype="3"><datafmt>silk</datafmt><fullmd5>{md5}</fullmd5>'
                    f'<fromnewmsgid>{server}</fromnewmsgid>{extra}</dataitem>')
        inner = '<recordinfo><datalist>'+voice(damaged,11,'<datadesc>原有描述</datadesc>')+'</datalist></recordinfo>'
        rows = [(1,3,voice(self.blob)), (2,14,f'<dataitem datatype="17"><recorditem>{escape(inner)}</recorditem></dataitem>'),
                (3,3,voice(self.blob,11,'<voicetrans transtext="原文 &gt; 1"/>')),
                (4,3,voice(server=12)), (5,3,voice(server=13))]
        (self.db/'favorite').mkdir()
        with closing(sqlite3.connect(self.db/'favorite/favorite.db')) as con, con:
            con.execute('CREATE TABLE fav_db_item(local_id INTEGER PRIMARY KEY,type INTEGER,flag INTEGER,'
                        'update_time INTEGER,content TEXT,fromusr TEXT,realchatname TEXT)')
            con.executemany("INSERT INTO fav_db_item VALUES (?,?,0,1800000000,?,'friend','')",
                            [(i,k,f'<favitem><datalist>{xml}</datalist></favitem>') for i,k,xml in rows])
        self.recognize = Mock(return_value='本地识别结果')

    def export(self, label, ids, **options):
        out = self.root/label
        out.mkdir()
        result = export_favorites(self.archive, self.library, dict(ids=ids,**options), out, ASSETS,
                                  lambda *_: None, lambda: None, lambda _: None, transcribe=self.recognize)
        records = json.loads((out/'data.json').read_text('utf8'))['items']
        items = {row['id']:row for row in records}
        reports = {r['id']:r for r in map(json.loads,(out/'resource-report.jsonl').read_text('utf8').splitlines())}
        return out, items, reports, result['resource_summary']

    def test_modes_and_parallel_workers_keep_voice_choice_and_native_text(self):
        for mode, workers in [('text', 1), ('both', 3), ('text', 3)]:
            with self.subTest(mode=mode, workers=workers), patch('core.account_exporting.export_worker_limit', return_value=workers):
                self.recognize.reset_mock()
                out, rows, reports, stats = self.export(mode+str(workers), ['1','2','3'], voiceTranscription=mode)
                self.assertEqual(self.recognize.call_count, 2)
                self.assertTrue(all(call.args[0] == self.blob for call in self.recognize.call_args_list))
                for key, item in rows.items():
                    block = item['blocks'][0]
                    if key == '2':
                        block = block['children'][0]
                        self.assertIn('原有描述', block['text'])
                    expected = '原文 > 1' if key == '3' else '本地识别结果'
                    self.assertIn(expected, block['text'])
                    self.assertIn(expected.replace('>',r'\>'), (out/item['markdown']).read_text('utf8'))
                    self.assertEqual(bool(block['resources']), mode == 'both')
                    self.assertEqual(reports[key]['missing'], 0)
                self.assertEqual(stats['available'], 3 if mode == 'both' else 0)
                self.assertEqual(bool(list(out.rglob('*.wav'))), mode == 'both')
                self.assertFalse(list(out.rglob('*.silk')))

    def test_native_text_and_skip_do_not_read_audio_or_start_the_model(self):
        with patch.object(FavoriteResources, 'index', side_effect=AssertionError('unexpected scan')), \
             patch.object(FavoriteResources, 'voice_candidates', side_effect=AssertionError('unexpected query')):
            _, rows, _, _ = self.export('native', ['3'], voice_transcription='text')
            self.assertEqual(rows['3']['blocks'][0]['text'], '原文 > 1')
            _, rows, reports, stats = self.export('skip', ['1','2','3'], skipDownloadResourceTypes=['audio'])
            self.assertEqual(stats['skipped'], 3)
            self.assertTrue(all(r['missing']==0 for r in reports.values()))
        _, rows, _, _ = self.export('default', ['1','3'])
        self.assertTrue(all(row['blocks'][0]['resources'] for row in rows.values()))
        self.recognize.assert_not_called()

    def test_text_only_malformed_missing_silent_and_cancelled_audio(self):
        self.recognize.return_value = ''
        out, items, reports, stats = self.export('silent', ['1','4','5'], voiceTranscription='text')
        self.assertEqual((stats['unsupported'],stats['missing']), (1,1))
        self.assertEqual((reports['4']['unsupported'],reports['5']['missing']), (1,1))
        self.assertIn('未识别', items['1']['blocks'][0]['text'])
        self.assertIn('无法解码', items['4']['blocks'][0]['notice'])
        self.assertFalse(list(out.rglob('*.silk')))
        self.assertFalse(list(out.rglob('*.wav')))
        self.recognize.side_effect = InterruptedError()
        with self.assertRaises(InterruptedError):
            self.export('cancel', ['1'], voiceTranscription='both')

    def test_missing_plugin_rejects_only_explicit_transcription(self):
        service = Service(ASSETS, self.root/'state')
        self.addCleanup(service.shutdown)
        service.library = self.library
        service.config['export_dir'] = str(self.root/'out')
        with self.assertRaisesRegex(ValueError,'安装并启用'):
            service.export_account(dict(kind='favorites', ids=['1'], voiceTranscription='text'))
        self.assertFalse(service.config['tasks'])
        service.export_account(dict(kind='favorites', ids=['1']))
        service.pool.shutdown(wait=True)
        job = service.config['tasks'][-1]
        self.assertEqual(job['status'], 'completed', job['detail'])
        self.assertNotIn('plugin', job)
