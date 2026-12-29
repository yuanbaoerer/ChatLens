"""Compare the index with the source reader on disposable synthetic snapshots."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from core import mcp_history as history, mcp_index as index
from core.data import Archive
from tests.test_core import SESSION, fixture
from wx4.reader import Wx4Data

GROUP = Wx4Data.msg_table_for(SESSION)
FRIEND = Wx4Data.msg_table_for('friend')


with closing(sqlite3.connect(':memory:')) as probe:
    HAS_FTS = probe.execute("SELECT sqlite_compileoption_used('ENABLE_FTS5')").fetchone()[0]


@unittest.skipUnless(HAS_FTS, 'SQLite requires FTS5')
class IndexTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))/'snapshot'
        self.db = self.enterContext(closing(sqlite3.connect(':memory:')))
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA trusted_schema=OFF')
        self.db.execute('BEGIN')

    def compare_pages(self, archive, sessions, term, direction='all', filters=None):
        before = None
        pages = 0
        while True:
            args = archive, sessions, filters or {}, direction, term.casefold(), 2, before
            expected = history.search(*args)
            self.assertEqual(index.search(self.db, *args), expected)
            before = expected[1]
            if not before:
                break
            pages += 1
            self.assertLess(pages, 30)

    def test_search_and_analysis_match_the_live_reader_across_pages_and_scopes(self):
        library = fixture(self.root, count=18)
        for path in (self.root/'message').glob('message_*.db'):
            with closing(sqlite3.connect(path)) as con, con:
                con.executemany(f'UPDATE "{GROUP}" SET create_time=? WHERE local_id=?',
                                [(None, 1), (None, 2), (1.25, 3), ('broken', 5), (b'broken', 6)])
                con.execute(f'CREATE TABLE "{FRIEND}" AS SELECT * FROM "{GROUP}" WHERE local_id<=7')
                con.execute(f'UPDATE "{FRIEND}" SET message_content=?',
                            ('汉字 / STRAßE 😂 "OR" 报价 报价 message',))
        with closing(Archive(library)) as archive:
            sessions = archive.sessions()
            self.assertEqual(len(sessions), 2)
            self.assertEqual(index.sync(self.db, archive, sessions)['total'], 25)
            self.assertTrue(self.db.in_transaction)
            self.assertIsNone(self.db.execute('SELECT chars FROM ix_terms LIMIT 1').fetchone()[0])
            for term in ('message', 'STRASSE 😂', '字', '报价', '压缩', '"OR"', 'e 1', '同事', 'no match'):
                self.compare_pages(archive, sessions, term)
            for group, direction, dates in [(sessions[::-1], 'all', {}),
                                            (sessions[:1], 'outgoing', {'start': 1800000000}),
                                            (sessions, 'incoming', {'end': 1800000003}),
                                            (sessions, 'unknown', {}), ([], 'all', {})]:
                self.compare_pages(archive, group, 'message', direction, dates)
                for terms in ({'报价': '报价', 'MESSAGE': 'message', '压缩': '压缩', '无': '无'},
                              {'Message': 'message'}, {}):
                    for top in (1, 10):
                        args = archive, group, dates, direction, terms, top, 3 if terms else 0
                        self.assertEqual(index.analyze(self.db, *args), history.analyze(*args))

    def test_incremental_reuses_rows_and_handles_edits_backfill_and_deletes(self):
        library = fixture(self.root)
        with closing(Archive(library)) as archive:
            sessions = archive.sessions()
            self.assertEqual(index.sync(self.db, archive, sessions)['added'], 1050)
            with patch.object(archive.data, '_build_msg', side_effect=AssertionError):
                self.assertEqual(index.sync(self.db, archive, sessions)['reused'], 1050)
        with closing(sqlite3.connect(self.root/'message/message_0.db')) as con, con:
            con.execute(f'DELETE FROM "{GROUP}" WHERE local_id IN (1,1023,1049)')
            con.execute(f'UPDATE "{GROUP}" SET message_content=? WHERE local_id=13', ('修改后',))
            con.execute(f'INSERT INTO "{GROUP}" VALUES (0,"0",1,0,1,1,"补录",NULL,NULL)')
            con.execute(f'INSERT INTO "{GROUP}" VALUES (1051,"1051",1,0,1,2,"新消息",NULL,NULL)')
        with closing(Archive(library)) as archive:
            stats = index.sync(self.db, archive, sessions)
            if sqlite3.sqlite_version_info >= (3, 43):
                self.assertEqual(stats, dict(added=3, deleted=4, reused=1046, total=1049))
            self.assertEqual(stats['total'], 1049)
            for term in ('补录', '新消息', '修改后', '压缩', 'message 1048'):
                self.compare_pages(archive, sessions, term)
            self.assertEqual(index.sync(self.db, archive, [])['deleted'], 1049)
            self.assertEqual(self.db.execute('SELECT count(*) FROM ix_sources').fetchone()[0], 0)
            self.assertFalse(index.search(self.db, archive, sessions, {}, 'all', 'message', 2, None)[0])
            self.assertTrue(self.db.in_transaction)

    def test_rebuild_old_contentless_tables_even_after_sqlite_upgrade(self):
        library = fixture(self.root, count=8)
        with closing(Archive(library)) as archive, patch.object(sqlite3, 'sqlite_version_info', (3, 42, 0)):
            sessions = archive.sessions()
            index.sync(self.db, archive, sessions)
        with closing(sqlite3.connect(self.root/'message/message_0.db')) as con, con:
            con.execute(f'INSERT INTO "{GROUP}" VALUES (0,"0",1,0,1,1,"补录",NULL,NULL)')
            con.execute(f'DELETE FROM "{GROUP}" WHERE local_id=3')
        with closing(Archive(library)) as archive:
            stats = index.sync(self.db, archive, sessions)
            self.assertEqual(stats, dict(added=8, deleted=8, reused=0, total=8))
            self.compare_pages(archive, sessions, 'message')
            self.compare_pages(archive, sessions, '补录')

    def test_contact_changes_only_refresh_dependent_text_and_direction(self):
        library = fixture(self.root, count=8)
        with closing(sqlite3.connect(self.root/'message/message_0.db')) as con, con:
            con.execute(f'UPDATE "{GROUP}" SET message_content=? WHERE local_id=1', ('newcontact:\n正文',))
            con.execute(f'UPDATE "{GROUP}" SET local_type=10000,message_content=? WHERE local_id=3',
                        ('<sysmsg><template>$username$到了</template><username>friend</username></sysmsg>',))
        with closing(Archive(library)) as archive:
            sessions = archive.sessions()
            index.sync(self.db, archive, sessions)
            self.compare_pages(archive, sessions, 'newcontact')
            self.compare_pages(archive, sessions, '同事到了')
        with closing(sqlite3.connect(self.root/'contact/contact.db')) as con, con:
            con.execute("UPDATE contact SET remark='新名字' WHERE username='friend'")
            con.execute("INSERT INTO contact(id,username) VALUES(4,'newcontact')")
        with closing(Archive(library)) as archive:
            stats = index.sync(self.db, archive, sessions)
            if sqlite3.sqlite_version_info >= (3, 43):
                self.assertEqual(stats['reused'], 6)
            self.compare_pages(archive, sessions, 'newcontact')
            self.compare_pages(archive, sessions, '同事到了')
            self.compare_pages(archive, sessions, '新名字到了')
        with closing(sqlite3.connect(self.root/'message/message_1.db')) as con, con:
            con.execute('UPDATE Name2Id SET user_name=? WHERE rowid=2', (library['wxid'],))
        with closing(Archive(library)) as archive:
            index.sync(self.db, archive, sessions)
            self.compare_pages(archive, sessions, 'message', 'outgoing')
            self.compare_pages(archive, sessions, 'message', 'incoming')
