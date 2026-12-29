"""Use synthetic SQLite snapshots only. No desktop client or user data is needed."""
from contextlib import closing
from pathlib import Path
import os
import sqlite3
import tempfile
import unittest

from core.data import Archive, validate_root
from core import mcp_history, mcp_index
from core.service import Service
from tests.test_core import SESSION, USER, fixture
from wx4.reader import Wx4Data


class SnapshotCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.base = self.tmp / 'backup'
        self.lib = fixture(self.base, 12)
        self.session = self.base / 'session/session.db'
        self.shard = self.base / 'message/message_1.db'
        self.table = Wx4Data.msg_table_for(SESSION)
        self.service = Service(Path('ui'), self.tmp / 'state')
        self.addCleanup(self.service.shutdown)

    def test_aliases_in_mixed_shards_work_in_queries_paging_and_search(self):
        with closing(sqlite3.connect(self.shard)) as db, db:
            for col, alias in (('local_id','localId'), ('server_id','MsgSvrID'), ('create_time','CreateTime'),
                               ('real_sender_id','realSenderId'), ('local_type','msg_type'),
                               ('message_content','MESSAGE_CONTENT')):
                db.execute(f'ALTER TABLE "{self.table}" RENAME COLUMN {col} TO {alias}')
            db.execute(f'ALTER TABLE "{self.table}" RENAME TO "BIZ{self.table.upper()}"')
            db.execute('ALTER TABLE Name2Id RENAME COLUMN user_name TO userName')
            db.execute('ALTER TABLE Name2Id RENAME TO Name2Id_1')
        with closing(Archive(self.lib)) as archive:
            sessions = archive.sessions()
            self.assertEqual(len(sessions), 1)
            opts = dict(start=1800000001, end=1800000001)
            self.assertEqual(archive.message_count(SESSION, opts), 4)
            self.assertEqual(len(list(archive.messages(SESSION, opts))), 4)
            rows = list(archive.messages(SESSION))
            self.assertEqual(len(rows), 12)
            self.assertEqual([m['local_id'] for m in rows if m['sender_wxid'] == USER], [1,4,7,10])
            self.assertEqual({m['server_id'] for m in rows}, set(map(str,range(1,13))))
            for page in range(1,5):
                visible,total = archive.numbered_page(SESSION, {}, page, 3)
                self.assertEqual(total, 12)
                self.assertEqual([m['local_id'] for m in visible],
                                 [m['local_id'] for m in rows[::-1][3*page-3:3*page]])
            args = archive,sessions,{},'all','message',3,None
            first = mcp_history.search(*args)
            self.assertIsNotNone(first[1])
            with closing(sqlite3.connect(':memory:')) as index:
                if not index.execute("SELECT sqlite_compileoption_used('ENABLE_FTS5')").fetchone()[0]:
                    return
                index.row_factory = sqlite3.Row
                self.assertEqual(mcp_index.sync(index, archive, sessions)['total'], 12)
                self.assertEqual(mcp_index.search(index, *args), first)
                nxt = (*args[:-1],first[1])
                self.assertEqual(mcp_index.search(index,*nxt), mcp_history.search(*nxt))

    def test_session_aliases_and_compressed_only_rows_work_without_defaults(self):
        import zstandard
        with closing(sqlite3.connect(self.session)) as db, db:
            db.execute('ALTER TABLE SessionTable RENAME COLUMN username TO user_name')
            db.execute('ALTER TABLE SessionTable RENAME COLUMN last_timestamp TO lastTimestamp')
            db.execute('ALTER TABLE SessionTable RENAME TO sessiontable_alt')
            db.execute('ALTER TABLE sessiontable_alt RENAME TO sessiontable')
        with closing(sqlite3.connect(self.shard)) as db, db:
            db.execute(f'ALTER TABLE "{self.table}" RENAME COLUMN real_sender_id TO sender_id')
            db.execute(f'UPDATE "{self.table}" SET compress_content=message_content')
            db.execute(f'UPDATE "{self.table}" SET compress_content=? WHERE local_id=4',
                       (zstandard.ZstdCompressor().compress("测试消息".encode()),))
            db.execute(f'ALTER TABLE "{self.table}" RENAME COLUMN message_content TO unknown_body')
        self.assertEqual(validate_root(self.base), str(self.base))
        with closing(Archive(self.lib)) as archive:
            session, = archive.sessions()
            self.assertEqual((session['username'],session['last_time']), (SESSION,1800000000))
            hit, = archive.messages(SESSION, {'query':'测试消息'})
            self.assertEqual((hit['local_id'],hit['sender_wxid']), (4,USER))
        with closing(sqlite3.connect(self.shard)) as db, db:
            db.execute(f'ALTER TABLE "{self.table}" RENAME COLUMN compress_content TO unknown_bytes')
        with closing(Archive(self.lib)) as archive, self.assertRaisesRegex(ValueError, '结构不受支持'):
            list(archive.messages(SESSION))

    def test_repeated_pages_share_schema_but_not_across_snapshot_reopens(self):
        opts = dict(start=1800000000)
        with closing(Archive(self.lib)) as archive:
            traces = []
            for db in archive.data.msg_dbs:
                db.set_trace_callback(traces.append)
            for _ in range(3):
                rows, count = archive.numbered_page(SESSION, opts, 1, 5)
                self.assertEqual((count,len(rows)), (12,5))
            schema = [sql for sql in traces if sql.startswith('PRAGMA table_info') and self.table in sql]
            self.assertLessEqual(len(schema), 2)
        with closing(sqlite3.connect(self.shard)) as db, db:
            db.execute(f'ALTER TABLE "{self.table}" RENAME COLUMN message_content TO StrContent')
        with closing(Archive(self.lib)) as archive:
            self.assertEqual([m['local_id'] for m in archive.messages(SESSION, {'query':'message 1'})],[2,12])

    def test_a_missing_known_shard_stops_later_reads_without_guessing_numbers(self):
        self.shard.rename(self.shard.with_name('message_17.db'))
        self.service.import_archive(self.base)
        with closing(self.service.archive()) as archive:
            self.assertEqual(archive.message_count(SESSION,{}), 12)
        self.shard.with_name('message_17.db').unlink()
        with self.assertRaisesRegex(ValueError,'消息库文件列表'):
            self.service.archive()

    def test_multiple_orphaned_backups_are_not_merged(self):
        self.session.unlink()
        second = self.tmp/'second'
        fixture(second, 8)
        (second/'session/session.db').unlink()
        with self.assertRaises(ValueError):
            validate_root(self.tmp, problems={})

    def test_nested_orphaned_backups_cannot_change_sessions_or_mcp(self):
        from mcp_server import snapshot, open_snapshot
        self.service.import_archive(self.base)
        config = self.service.config_path
        revision = snapshot(config)['revision']
        for parent in (self.base, self.base/'message'):
            older = parent/'older'
            fixture(older, 3)
            (older/'session/session.db').unlink()
        self.assertEqual(snapshot(config)['revision'],revision)
        with open_snapshot(config) as (_,archive):
            self.assertEqual(archive.message_count(SESSION,{}),12)
        self.service.import_archive(self.base)
        with self.service.read_archive() as archive:
            self.assertEqual(archive.message_count(SESSION,{}),12)
        self.session.unlink()
        self.offer()()
        with self.service.read_archive() as archive:
            self.assertEqual(archive.message_count(SESSION,{}),12)

    def test_flat_backup_also_ignores_embedded_orphaned_backup(self):
        for folder in ('message','session','contact'):
            for path in (self.base/folder).iterdir():
                path.rename(self.base/path.name)
            (self.base/folder).rmdir()
        older = self.base/'older'
        fixture(older,3)
        (older/'session/session.db').unlink()
        with closing(Archive(self.lib)) as archive:
            self.assertEqual(archive.message_count(SESSION,{}),12)

    def test_duplicate_sessions_and_incomplete_member_do_not_duplicate_exports(self):
        with closing(sqlite3.connect(self.base/'contact/contact.db')) as db,db:
            db.execute('ALTER TABLE contact RENAME COLUMN username TO user_name')
            db.execute('INSERT INTO contact(id) VALUES (101)')
            db.execute('CREATE TABLE chat_room(id, username)')
            db.execute('INSERT INTO chat_room VALUES(3,?)',(SESSION,))
            db.execute('CREATE TABLE chatroom_member(room_id,member_id)')
            db.execute('INSERT INTO chatroom_member VALUES(3,101)')
        with closing(sqlite3.connect(self.session)) as db,db:
            db.executemany('INSERT INTO SessionTable VALUES (?,?,?,?)',
                           [(SESSION,1800000020,1800000020,'latest'),(SESSION,1799999999,1799999999,'older')])
        with closing(Archive(self.lib)) as archive:
            session, = archive.sessions()
            self.assertEqual((session['username'],session['summary']), (SESSION,'latest'))
            self.assertNotIn('#id:101',archive.data.contacts)
            self.assertEqual(archive.message_count(SESSION,{}),12)

    def test_bad_later_contact_page_does_not_block_readable_history(self):
        contacts = self.base/'contact/contact.db'
        with closing(sqlite3.connect(contacts)) as db,db:
            db.executemany('INSERT INTO contact(username,description) VALUES (?,?)',
                           ((f'friend{i}','a'*900) for i in range(120)))
            page = db.execute('PRAGMA page_count').fetchone()[0]
            size = db.execute('PRAGMA page_size').fetchone()[0]
        with contacts.open('r+b') as stream:
            stream.seek((page-1)*size)
            stream.write(bytes(size))
        with closing(Archive(self.lib)) as archive:
            self.assertEqual(archive.sessions()[0]['display'],'测试群')
            self.assertEqual(archive.message_count(SESSION,{}),12)

    def test_unknown_required_column_never_becomes_a_fabricated_id(self):
        with closing(sqlite3.connect(self.shard)) as db, db:
            db.execute(f'ALTER TABLE "{self.table}" RENAME COLUMN local_id TO unrelated')
        with closing(Archive(self.lib)) as archive, self.assertRaisesRegex(ValueError, '结构不受支持'):
            list(archive.messages(SESSION))

    def test_partial_open_always_requires_confirmation_and_keeps_original(self):
        previous = self.tmp/'previous'
        fixture(previous, 5)
        self.service.import_archive(previous)
        self.session.unlink()
        with self.assertRaises(ValueError):
            self.service.import_archive(self.base)
        confirm = self.offer()
        self.assertEqual(self.service.library['root'], str(previous))
        state = confirm()
        self.assertEqual(state['library']['partial_shards'],1)
        with closing(self.service.archive()) as archive:
            self.assertEqual(len(list(archive.messages(SESSION))),12)
        with self.assertRaises(ValueError):
            self.service.preview_incremental(folder=self.tmp)

    def test_broken_and_missing_sources_do_not_drop_another_shard_silently(self):
        self.session.write_bytes(b'corrupt')
        self.shard.write_bytes(b'')
        state = self.offer()()
        self.assertEqual(state['library']['partial_shards'],2)
        with closing(self.service.archive()) as archive:
            self.assertEqual(archive.message_count(SESSION,{}),6)

    def test_no_message_rows_never_replaces_previous_backup(self):
        self.service.demo()
        self.session.unlink()
        self.shard.write_bytes(b'')
        with closing(sqlite3.connect(self.shard.with_name('message_0.db'))) as db, db:
            db.execute(f'DELETE FROM "{self.table}"')
        with self.assertRaises(ValueError):
            self.offer()
        self.assertTrue(self.service.library['demo'])

    def test_gui_and_mcp_reject_a_disappearing_database_after_admission(self):
        from mcp_server import snapshot, ToolError
        self.service.import_archive(self.base)
        self.assertTrue(snapshot(self.service.config_path)['complete'])
        for file in (self.session,self.shard):
            moved = file.with_suffix('.bak')
            file.rename(moved)
            with self.assertRaises(ToolError):
                snapshot(self.service.config_path)
            with self.assertRaises(ValueError):
                self.service.archive()
            moved.rename(file)
        self.assertTrue(snapshot(self.service.config_path)['complete'])

    def test_malformed_table_does_not_hide_other_chats_in_same_shard(self):
        with closing(sqlite3.connect(self.shard)) as db,db:
            db.execute(f'CREATE TABLE "{Wx4Data.msg_table_for("broken")}" (content TEXT)')
        state = self.offer()()
        self.assertEqual(state['library']['partial_shards'], 1)
        with closing(self.service.archive()) as archive:
            self.assertEqual(archive.message_count(SESSION,{}),12)
            self.assertEqual([row['username'] for row in archive.sessions()],[SESSION])
        with self.assertRaises(ValueError):
            self.service.preview_incremental(folder=self.tmp)

    def test_unreadable_table_data_page_leaves_other_tables_available(self):
        table = Wx4Data.msg_table_for('damaged')
        with closing(sqlite3.connect(self.shard)) as db, db:
            db.execute(f'CREATE TABLE "{table}" AS SELECT * FROM "{self.table}"')
            db.execute(f'CREATE INDEX still_valid ON "{table}" (local_id)')
            page = db.execute('SELECT rootpage FROM sqlite_master WHERE name=?',(table,)).fetchone()[0]
            size = db.execute('PRAGMA page_size').fetchone()[0]
        # Only damage a page of the synthetic database, leaving the catalog and index intact.
        with self.shard.open('r+b') as stream:
            stream.seek((page-1)*size)
            stream.write(bytes(size))
        state = self.offer()()
        self.assertEqual(state['library']['partial_shards'], 1)
        with closing(self.service.archive()) as archive:
            self.assertEqual([r['username'] for r in archive.sessions()], [SESSION])
            self.assertEqual(len(list(archive.messages(SESSION))), 12)

    def test_partial_open_rejects_same_size_edits_with_restored_mtime(self):
        self.session.unlink()
        confirm = self.offer()
        info = self.shard.stat()
        with closing(sqlite3.connect(self.shard)) as db,db:
            db.execute(f'UPDATE "{self.table}" SET server_id="7" WHERE local_id=2')
        os.utime(self.shard, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertEqual(self.shard.stat().st_size, info.st_size)
        try:
            response = confirm()
        except ValueError as exc:
            self.assertIn('变化', str(exc))
        else:
            self.assertIn('partial', response)
        self.assertIsNone(self.service.library)

    def offer(self):
        result = self.service.import_archive(self.base, interactive=True)
        self.assertTrue(result['partial'])
        job = self.service.state()['tasks'][0]
        return lambda: self.service.open_partial(job['id'])

    def test_live_inventory_includes_only_required_message_databases(self):
        self.shard.unlink()
        job=self.service._new_job('connect','synthetic')
        expected=['message/message_0.db','message/message_1.db','message/message_fts.db','message/media_0.db']
        self.service._run(job, lambda:self.service._inspect_snapshot(job, self.lib, lambda:None, expected))
        self.assertEqual(job['error_code'],'partial_snapshot')
        self.assertEqual(job['diagnostic']['missing_shards'],1)
        self.service.open_partial(job['id'])
        with closing(self.service.archive()) as archive:
            self.assertEqual(archive.message_count(SESSION,{}),6)

    def test_confirmation_does_not_switch_to_a_replaced_backup(self):
        self.session.unlink()
        confirm=self.offer()
        with closing(sqlite3.connect(self.shard)) as db,db:
            db.execute(f'DELETE FROM "{self.table}"')
        with self.assertRaises(ValueError):
            confirm()
        self.assertIsNone(self.service.library)

    def test_full_task_history_does_not_discard_new_confirmation(self):
        self.service.config['tasks']=[dict(id=str(i),kind='export',title='done',status='completed',finished_at=i+1)
                                      for i in range(80)]
        self.session.unlink()
        confirm = self.offer()
        self.assertEqual(len(self.service.config['tasks']),80)
        self.assertTrue(self.service.state()['tasks'][0]['can_open_partial'])
        self.assertEqual(confirm()['library']['partial_shards'],1)

    def test_repaired_or_replaced_snapshot_requires_new_confirmation(self):
        original = self.shard.read_bytes()
        self.shard.write_bytes(b'bad')
        confirm = self.offer()
        self.shard.write_bytes(original)
        with self.assertRaisesRegex(ValueError,'变化'):
            confirm()
        self.assertIsNone(self.service.library)
        self.session.unlink()
        job=self.service._new_job('connect','synthetic')
        self.service._run(job, lambda:self.service._inspect_snapshot(job,self.lib,lambda:None))
        self.assertEqual(job.get('error_code'),'partial_snapshot')
        with closing(sqlite3.connect(self.shard)) as db,db:
            db.execute(f'DELETE FROM "{self.table}"')
        with self.assertRaisesRegex(ValueError,'变化'):
            self.service.open_partial(job['id'])
        self.assertIsNone(self.service.library)

    def test_windows_config_encodings(self):
        from unittest.mock import patch
        from wx4 import paths
        folder=self.tmp/'Tencent/xwechat/config'
        folder.mkdir(parents=True)
        location=self.tmp/'目录'
        location.mkdir()
        config=folder/'custom.ini'
        with patch.dict('os.environ', APPDATA=str(self.tmp)):
            for enc in ('utf-8','utf-8-sig','utf-16','gbk'):
                config.write_text(str(location),encoding=enc)
                self.assertEqual(paths._roots_from_config(), [str(location)], enc)
            config.write_bytes(b'\xfe\xff'+str(location).encode('utf-16-be'))
            self.assertEqual(paths._roots_from_config(), [str(location)])
            with patch.object(paths,'_documents_dir',return_value=str(location)):
                for token in ('MyDocument:','MyDocument:5','MyDocument:32773'):
                    config.write_text(token,encoding='utf-16')
                    self.assertEqual(paths._roots_from_config(), [str(location)])
