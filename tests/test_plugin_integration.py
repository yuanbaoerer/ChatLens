"""Optional local integration check: MOECT_PLUGIN_ZIP and MOECT_PLUGIN_WAV."""
import json
import os
import sqlite3
import tempfile
import time
import unittest
import wave
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pysilk
from core.exporting import FORMATS
from core.service import Service
from core.sqlite_export import message_table
from tests.test_core import SESSION, fixture
from tests.test_resources import ASSETS


@unittest.skipUnless(os.environ.get('MOECT_PLUGIN_ZIP') and os.environ.get('MOECT_PLUGIN_WAV'),
                     'Standalone plugin package and public speech sample not supplied')
class PluginIntegration(unittest.TestCase):
    def test_package_to_archive(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='Moect 插件 '))).resolve()
        with wave.open(os.environ['MOECT_PLUGIN_WAV']) as sample:
            blob = pysilk.encode(sample.readframes(sample.getnframes()), sample_rate=sample.getframerate())
        fixture(root/'db', count=2)
        for path in (root/'db/message').glob('message_*.db'):
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(f'UPDATE {message_table(SESSION)} SET local_type=34, message_content=?',
                           ('<msg><voicemsg voicelength="5600"/></msg>',))
        self.enterContext(patch('core.media_codec.app_data_root', return_value=root/'state'))
        self.enterContext(patch('wx4.reader.Wx4Data.voice_blobs', side_effect=lambda *_:iter([blob])))
        svc = Service(ASSETS, root/'state')
        self.addCleanup(svc.shutdown)
        def plugin():
            return next(item for item in svc.state()['plugins'] if item['id']=='sensevoice')
        def wait():
            deadline = time.monotonic()+60
            while svc.plugins.operation and time.monotonic()<deadline:
                time.sleep(0.04)
            self.assertEqual(plugin()['phase'], 'idle', plugin())
        def export(fmt, mode):
            svc.call('export',dict(sessions=[SESSION],includeAvatars=False,format=fmt,voiceTranscription=mode))
            svc.pool.submit(lambda:None).result(timeout=60)
            job=svc.config['tasks'][-1]
            self.assertEqual(job['status'],'completed',job['detail'])
            path=Path(job['files'][0]['path'])
            self.assertEqual(job['count'], 2)
            self.assertEqual(job.get('plugin'), None if mode=='off' else 'sensevoice')
            self.assertEqual(len(list(path.parent.rglob('*.wav'))),0 if mode=='text' else 2)
            return path
        def originals():
            with patch('core.transcription.Transcriber.__init__', side_effect=AssertionError('unexpected worker')):
                for fmt in sorted(FORMATS):
                    with self.subTest(format=fmt, installed=plugin()['installed'], enabled=plugin()['enabled']):
                        export(fmt, 'off')

        self.assertFalse(plugin()['installed'])
        svc.import_archive(root/'db')
        (root/'out').mkdir()
        svc.set_export_directory(root/'out')
        originals()
        with self.assertRaises(ValueError):
            export('json', 'text')
        svc.plugins.import_path(os.environ['MOECT_PLUGIN_ZIP'])
        wait()
        self.assertTrue(plugin()['enabled'])
        files = list((svc.root/'plugins/sensevoice').rglob('*'))
        self.assertEqual(sum(f.stat().st_size for f in files if f.is_file()), plugin()['installedSize'])
        originals()
        first=export('json','text')
        messages=json.loads(first.read_text(encoding='utf8'))['messages']
        text=messages[0]['text']
        self.assertTrue(text and messages[0]['extra']['voice_transcript_source']=='local')
        self.assertEqual(messages[1]['text'],text)
        with patch('core.transcription.Transcriber._recognize',side_effect=AssertionError('cache miss')):
            for fmt in sorted(FORMATS):
                for mode in ('both', 'text'):
                    with self.subTest(format=fmt, mode=mode):
                        path=export(fmt, mode)
                        if fmt=='html':
                            self.assertIn(text,next(path.parent.glob('c*.js')).read_text(encoding='utf8'))
        svc.call('plugin_toggle',dict(id='sensevoice',enabled=False))
        self.assertFalse(plugin()['enabled'])
        originals()
        with self.assertRaises(ValueError):
            export('json', 'both')
        svc.call('plugin_uninstall',dict(id='sensevoice'))
        wait()
        self.assertFalse(plugin()['installed'])
        self.assertFalse((svc.root/'plugins/sensevoice').exists())
        unrelated = svc.storage_root/'transcript-cache'/'notes.txt'
        unrelated.write_bytes(b'keep')
        svc.call('storage_cleanup',{})
        svc.pool.submit(lambda:None).result(timeout=60)
        self.assertEqual(svc.config['tasks'][-1]['status'],'completed')
        self.assertEqual(unrelated.read_bytes(), b'keep')
        self.assertFalse(list((svc.storage_root/'transcript-cache').rglob('*.sqlite')))
