"""An exported file may be shared separately from its enclosing folder."""
import csv
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape
from zipfile import ZipFile

from core.exporting import PARTIAL_NOTICE
from core.service import Service
from core.sqlite_export import message_table
from tests.test_core import SESSION, fixture


class PartialFormatTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.service = Service(Path(__file__).resolve().parents[1]/'ui', root/'state')
        self.addCleanup(self.service.shutdown)
        self.service.config['export_dir'] = str(root/'output')
        library = fixture(root/'db', count=6)
        with closing(sqlite3.connect(root/'db/session/session.db')) as db, db:
            db.execute("INSERT INTO SessionTable VALUES ('friend',1800000000,1800000000,'')")
        with closing(sqlite3.connect(root/'db/message/message_0.db')) as db, db:
            db.execute(f'CREATE TABLE {message_table("friend")} AS SELECT * FROM {message_table(SESSION)} LIMIT 1')
        library['excluded_shards'] = [str(Path('message/message_1.db'))]
        self.service.library = library

    def export(self, fmt, **options):
        with patch.object(self.service.pool, 'submit') as submit:
            self.service.call('export', {'format':fmt, 'sessions':[SESSION], 'archiveZip':False, **options})
        run, job, work = submit.call_args.args
        run(job, work)
        self.assertEqual(job['status'], 'completed', job['detail'])
        if self.service.library.get('excluded_shards'):
            self.assertEqual(job['partial_shards'], 1)
            self.assertFalse(job['incremental'])
        return self.service.task_file(job['id'])

    def test_files_and_indexes_keep_the_partial_warning(self):
        for fmt in ('html', 'txt', 'md', 'json', 'jsonl'):
            with self.subTest(fmt=fmt):
                path = self.export(fmt)
                self.assertIn(PARTIAL_NOTICE, (path.parent.parent/'index.html' if fmt == 'html'
                                              else path.parent/'index.html').read_text(encoding='utf-8'))
                text = path.read_text(encoding='utf-8')
                if fmt == 'html':
                    view = json.JSONDecoder().raw_decode(text.split('const manifest=', 1)[1])[0]
                    self.assertTrue(view['partial'])
                    self.assertEqual(view['count'], 3)
                    self.assertIn(PARTIAL_NOTICE, text)
                elif fmt in ('json', 'jsonl'):
                    doc = json.loads(text.splitlines()[0] if fmt == 'jsonl' else text)
                    self.assertTrue(doc['metadata']['partial'])
                else:
                    self.assertIn(PARTIAL_NOTICE, text.split('message 0')[0])
                    self.assertEqual(text.count('message '), 3)

    def test_forward_pages_and_downloads_inherit_the_warning(self):
        inner = ('<recordinfo><datalist><dataitem datatype="1"><datadesc>内层</datadesc>'
                 '</dataitem></datalist></recordinfo>')
        body = ('<msg><appmsg><type>19</type><title>转发</title><recorditem><![CDATA['
                '<recordinfo><datalist><dataitem datatype="17"><recorditem>' + escape(inner) +
                '</recorditem></dataitem></datalist></recordinfo>]]></recorditem></appmsg></msg>')
        source = Path(self.service.library['root'])/'message/message_0.db'
        with closing(sqlite3.connect(source)) as db, db:
            db.execute(f'UPDATE {message_table(SESSION)} SET local_type=49, message_content=? WHERE local_id=1', (body,))
        for partial in (True, False):
            if not partial:
                self.service.library.pop('excluded_shards')
            files = list(self.export('html').parent.glob('forward_*.html'))
            self.assertEqual(len(files), 2)
            for page in files:
                html = page.read_text(encoding='utf-8')
                view = json.JSONDecoder().raw_decode(html.split('const manifest=', 1)[1])[0]
                self.assertEqual(view.get('partial', False), partial)
                data = json.loads(page.with_suffix('.json').read_text(encoding='utf-8'))
                self.assertEqual(data['metadata'].get('partial', False), partial)
                text = page.with_suffix('.txt').read_text(encoding='utf-8')
                self.assertEqual(PARTIAL_NOTICE in text, partial)
                self.assertIn('内层', text)

    def test_csv_has_no_dummy_messages_even_with_no_matches(self):
        for query, count in (('', 3), ('no such text', 0)):
            with self.export('csv', query=query).open(encoding='utf-8-sig', newline='') as stream:
                header, *rows = csv.reader(stream)
            self.assertEqual(header[-1], PARTIAL_NOTICE)
            self.assertEqual(len(rows), count)
            self.assertTrue(all(len(row) == 7 and row[-1] == '是' for row in rows))
        self.service.library.pop('excluded_shards')
        with self.export('csv').open(encoding='utf-8-sig', newline='') as stream:
            header, *rows = csv.reader(stream)
        self.assertEqual(header, ['时间','会话','发送者','类型','内容','消息ID'])
        self.assertEqual(len(rows), 6)

    def test_excel_keeps_its_header_and_filter_on_every_sheet(self):
        with patch('core.excel_export.EXCEL_ROWS', 4), ZipFile(self.export('xlsx')) as book:
            for number, last in ((1, 4), (2, 3)):
                sheet = ET.fromstring(book.read(f'xl/worksheets/sheet{number}.xml'))
                rows = sheet.findall('.//{*}row')
                self.assertIn(PARTIAL_NOTICE, ''.join(rows[0].itertext()))
                self.assertEqual(len(rows), last)
                self.assertEqual(sheet.find('.//{*}autoFilter').get('ref'), f'A2:J{last}')
                self.assertEqual(sheet.find('.//{*}pane').get('ySplit'), '2')

    def test_sqlite_merges_one_marker_without_changing_chats(self):
        for names in ([SESSION], [SESSION, 'friend']):
            with closing(sqlite3.connect(self.export('sqlite', sessions=names))) as db:
                self.assertEqual(db.execute('SELECT partial,notice FROM moect_metadata').fetchall(), [(1, PARTIAL_NOTICE)])
                self.assertCountEqual([row[0] for row in db.execute('SELECT username FROM SessionTable')], names)
                self.assertEqual(db.execute(f'SELECT count(*) FROM {message_table(SESSION)}').fetchone(), (3,))
        self.service.library.pop('excluded_shards')
        with closing(sqlite3.connect(self.export('sqlite', sessions=names))) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='moect_metadata'").fetchone())

    def test_zipped_batch_warns_in_directory_and_each_document(self):
        with ZipFile(self.export('txt', sessions=[SESSION, 'friend'], archiveZip=True)) as archive:
            pages = [name for name in archive.namelist() if name.endswith(('.txt', 'index.html'))]
            self.assertEqual(len(pages), 3)
            for name in pages:
                self.assertIn(PARTIAL_NOTICE, archive.read(name).decode())
