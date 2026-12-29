"""Offline plugin contract exercised on synthetic SILK and synthetic snapshots."""
import json
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

import pysilk

from core import incremental
from core.data import Archive
from core.export_options import export_preferences
from core.exporting import FORMATS, export_index, export_session
from core.resources import ResourceStore
from core.sqlite_export import message_table
from tests.test_core import SESSION, fixture
from tests.test_resources import ASSETS


class VoiceTranscriptionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch('core.media_codec.app_data_root', return_value=self.root/'cache'))
        self.library = fixture(self.root/'db', count=1)
        with closing(sqlite3.connect(self.root/'db/message/message_0.db')) as db, db:
            db.execute(f'UPDATE {message_table(SESSION)} SET local_type=34, message_content=?',
                       ('<msg><voicemsg voicelength="200"/></msg>',))
        self.archive = self.enterContext(closing(Archive(self.library)))
        self.session = self.archive.sessions()[0]
        self.blob = pysilk.encode(bytes(9600), sample_rate=24000)
        self.blobs = self.enterContext(patch.object(self.archive.data, 'voice_blobs',
                                                   side_effect=lambda *_: iter([self.blob])))
        self.worker = Mock(side_effect=self.transcribe)

    def transcribe(self, blob, wav):
        self.assertEqual(blob, self.blob)
        self.assertEqual(wav.read_bytes()[:4], b'RIFF')
        return '本地转写结果'

    def export(self, folder, fmt='json', mode='text', update=None, **options):
        folder.mkdir()
        return export_session(self.archive, self.session,
                              dict(format=fmt, voiceTranscription=mode, includeAvatars=False, **options),
                              folder, ASSETS, lambda n: None, lambda: None, update=update, transcribe=self.worker)

    def test_all_formats_share_one_transcript_and_respect_audio_choice(self):
        for fmt in FORMATS:
            for mode in ('both', 'text'):
                with self.subTest(format=fmt, mode=mode):
                    self.worker.reset_mock()
                    folder = self.root/(fmt+mode)
                    path = Path(self.export(folder, fmt, mode)['path'])
                    self.worker.assert_called_once()
                    self.assertFalse(self.worker.call_args.args[1].exists())
                    self.assertEqual(len(list(folder.rglob('*.wav'))), int(mode=='both'))
                    if fmt == 'html':
                        output = next(path.parent.glob('c*.js')).read_text('utf-8')
                    elif fmt == 'sqlite':
                        with closing(sqlite3.connect(path)) as db:
                            kind, output = db.execute(f'SELECT local_type,message_content FROM {message_table(SESSION)}').fetchone()
                        self.assertEqual(kind, 34 if mode=='both' else 1)
                    elif fmt == 'xlsx':
                        with zipfile.ZipFile(path) as book:
                            output = book.read('xl/worksheets/sheet1.xml').decode()
                    else:
                        output = path.read_text('utf-8-sig')
                    self.assertIn('本地转写结果', output)

    def test_native_text_avoids_model_and_only_reads_audio_if_saved(self):
        original = next(self.archive.messages(SESSION))
        original['_resource_source'] = '<msg><voicetrans transtext="已有 &amp; 正文"/></msg>'
        with patch.object(self.archive,'messages', side_effect=lambda *a,**k:iter([original])):
            for mode in ('text','both'):
                path = self.export(self.root/mode, mode=mode)['path']
                msg = json.loads(Path(path).read_text('utf-8'))['messages'][0]
                self.assertEqual(msg['text'], '已有 & 正文')
                self.assertEqual(msg['extra']['voice_transcript_source'], 'wechat')
                self.assertEqual(self.blobs.call_count, int(mode=='both'))
        self.worker.assert_not_called()

    def test_native_xml_keeps_literal_comparisons_and_escapes(self):
        examples = (
            ('<voicetrans transtext="A > B"/>', 'A > B'),
            ('<voicetrans transtext="&quot;A&quot;"/>\n&lt;voicetrans transtext=&quot;B&quot;/&gt;', '"A"'),
            ('&lt;voicetrans transtext=&quot;A &amp;amp; B&quot;/&gt;', 'A & B'),
            ('<voicetrans><transtext><![CDATA[A & B]]></transtext></voicetrans>', 'A & B'),
        )
        with closing(ResourceStore(self.archive.data, SESSION, self.root, transcribe=self.worker,
                                   options={'voiceTranscription':'text', 'includeAvatars':False})) as store:
            original = next(self.archive.messages(SESSION))
            for xml, expected in examples:
                with self.subTest(xml=xml):
                    msg = store.enrich(dict(original, _resource_source=xml))
                    self.assertEqual(msg['text'], expected)
        self.blobs.assert_not_called()
        self.worker.assert_not_called()

    def test_voice_without_server_id_preserves_each_recording(self):
        original = next(self.archive.messages(SESSION))
        with closing(ResourceStore(self.archive.data, SESSION, self.root, transcribe=self.worker,
                                   options={'voiceTranscription':'both', 'includeAvatars':False})) as store:
            paths = []
            for idx in (1, 2):
                self.blob = pysilk.encode(bytes(9600*idx), sample_rate=24000)
                msg = store.enrich(dict(original, local_id=idx, server_id='0'))
                paths.append(self.root/msg['resources'][0]['path'])
            self.assertLess(paths[0].stat().st_size, paths[1].stat().st_size)

    def test_sqlite_missing_audio_respects_text_only_without_changing_default(self):
        self.blobs.side_effect = lambda *_: iter(())
        for mode in ('text', 'off'):
            path = self.export(self.root/mode, 'sqlite', mode)['path']
            with closing(sqlite3.connect(path)) as db:
                kind, body = db.execute(f'SELECT local_type,message_content FROM {message_table(SESSION)}').fetchone()
            self.assertEqual(kind, 1 if mode == 'text' else 34)
            self.assertIn('没有这条语音', body)
        self.worker.assert_not_called()

    def test_off_skipped_quick_and_preview_do_not_start_plugin(self):
        self.assertEqual(export_preferences({}), export_preferences({'voiceTranscription':'off'}))
        with self.assertRaises(ValueError):
            export_preferences({'voiceTranscription':'unknown'})
        self.export(self.root/'quick', quickExport=True)
        self.export(self.root/'skip', skipDownloadResourceTypes=['audio'])
        self.blobs.assert_not_called()
        self.export(self.root/'off', mode='off')
        with closing(ResourceStore(self.archive.data, SESSION, self.root, preview=True, transcribe=self.worker,
                                   options={'voiceTranscription':'text', 'includeAvatars':False})) as store:
            self.assertEqual(store.enrich(next(self.archive.messages(SESSION)))['resources'][0]['kind'], 'audio')
        self.worker.assert_not_called()

    def test_silent_or_damaged_audio_and_cancellation(self):
        self.worker.side_effect = lambda *_: ''
        output = self.export(self.root/'silent')
        self.assertIn('未识别到清晰语音', Path(output['path']).read_text('utf-8'))
        self.worker.side_effect = InterruptedError
        with self.assertRaises(InterruptedError):
            self.export(self.root/'cancel')
        self.blob = b'#!SILK_V3'
        output = self.export(self.root/'damaged')
        self.assertIn('无法解码', Path(output['path']).read_text('utf-8'))
        self.assertFalse(list(self.root.rglob('*.silk')))
        self.assertFalse(list(self.root.rglob('*.wav')))

    def test_incremental_probe_does_not_infer_and_repair_replaces_missing_voice(self):
        account = incremental.owner(self.library)
        for fmt in ('html','json','jsonl'):
            for mode in ('both','text'):
                with self.subTest(format=fmt,mode=mode):
                    self.worker.reset_mock()
                    folder = self.root/(fmt+mode)
                    with patch.object(self.archive.data, 'voice_blobs', return_value=iter(())):
                        initial = self.export(folder,fmt,mode,incremental.ArchiveUpdate(account))
                    export_index(folder,[initial])
                    path = incremental.locate(folder)
                    plan = incremental.inspect(path, self.library, self.archive, lambda:None)
                    self.worker.assert_not_called()
                    row, = plan['rows']
                    self.assertEqual(len(row['repairs']), 1)
                    saved = row['manifest']
                    self.assertEqual(saved['export_options']['voice_transcription'], mode)
                    tracker = incremental.ArchiveUpdate(account,saved,'repair',row=row)
                    stage = self.root/('stage-'+fmt+mode)
                    self.export(stage,fmt,mode,tracker)
                    self.worker.assert_called_once()
                    row['manifest'] = tracker.manifest
                    incremental.publish(plan,[(row,stage/'data',tracker.group)])
                    current, = incremental.inspect(path,self.library,self.archive,lambda:None)['rows']
                    self.assertEqual(current['repairs'], {})
                    self.assertEqual(current['manifest']['resource_summary']['missing'], 0)
                    output = Path(initial['path'])
                    if fmt=='html':
                        output = output.parent/current['manifest']['chunks'][0]['file']
                    self.assertIn('本地转写结果',output.read_text('utf-8'))
                    self.assertEqual(len(list(folder.rglob('*.wav'))), int(mode=='both'))
