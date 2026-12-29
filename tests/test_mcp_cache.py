"""Exercise real MCP tools and desktop cache management with isolated SQLite data."""
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from mcp.server.fastmcp.exceptions import ToolError

from core import mcp_cache, mcp_index, storage
from core.service import Service
from mcp_server import create_server
from tests.test_core import SESSION, fixture
from wx4.reader import Wx4Data


class McpCacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = base/'state'
        self.service = Service(Path(__file__).resolve().parents[1]/'ui', self.root, desktop=True)
        self.addCleanup(self.service.shutdown)
        self.service.config['export_dir'] = str(base/'exports')
        self.service.library = self.service.config['library'] = fixture(base/'snapshot', count=18)
        self.shard = base/'snapshot/message/message_0.db'
        self.table = Wx4Data.msg_table_for(SESSION)
        self.service.save()
        self.server = create_server(self.root)

    async def call(self, tool, *, server=None, **args):
        _, response = await (server or self.server).call_tool(tool, args)
        return response

    def storage_job(self, target=None):
        with patch.object(self.service.pool, 'submit') as submit:
            self.service.storage_job('storage_migrate' if target else 'storage_cleanup', target)
        run, job, work = submit.call_args.args
        run(job, work)
        self.assertEqual(job['status'], 'completed', job['detail'])
        return job['freed_bytes']

    def cache_file(self):
        db, = (self.service.storage_root/'mcp-cache').glob('*/history.sqlite')
        return db

    async def test_desktop_migration_cleanup_and_rebuild_in_running_server(self):
        empty = await self.call('index_status')
        self.assertFalse(empty['current'])
        self.assertFalse((self.root/'mcp-cache').exists())
        built = await self.call('sync_index', revision=empty['revision'])
        self.assertEqual((built['added'], built['total']), (18, 18))
        self.assertEqual((await self.call('sync_index'))['reused'], 18)
        search = dict(query='压缩关键词')
        report = dict(keywords=['message'], samples=2)
        first = await self.call('search_history', **search)
        self.assertEqual([row['message_id'] for row in first['items']], ['13'])
        self.assertFalse(first['cached'])
        self.assertTrue(first['indexed'])
        stats = await self.call('analyze_history', **report)
        self.assertEqual(stats['matched'], 15)
        status = await self.call('index_status')
        self.assertEqual(status['cached_queries'], 2)
        original = self.cache_file()
        self.assertEqual(status['bytes'], original.stat().st_size)
        self.assertEqual(self.service.get_storage_info()['roots'][0]['categories']['mcp-cache'], status['bytes'])

        self.storage_job(self.root.parent/'new storage')
        moved = self.cache_file()
        self.assertFalse(original.exists())
        with patch('mcp_server.Archive', side_effect=AssertionError('Cache hits must not reopen the snapshot')):
            self.assertEqual(await self.call('search_history', **search), dict(first, cached=True))
            self.assertEqual(await self.call('analyze_history', **report), dict(stats, cached=True))
        self.assertEqual(self.storage_job(), status['bytes'])
        self.assertFalse(moved.exists())
        self.assertTrue(self.shard.exists())
        self.assertEqual(await self.call('index_status'), empty)
        self.assertFalse(moved.exists())
        self.assertEqual((await self.call('sync_index'))['added'], 18)
        self.assertTrue(moved.exists())
        self.assertEqual(await self.call('search_history', **search), first)

    async def test_identical_queries_do_not_cross_authorization_scopes(self):
        friend = Wx4Data.msg_table_for('friend')
        with closing(sqlite3.connect(self.shard)) as db, db:
            db.execute(f'CREATE TABLE "{friend}" AS SELECT * FROM "{self.table}" WHERE local_id=1')
        restricted = create_server(self.root, frozenset({'friend'}))
        self.assertEqual((await self.call('sync_index'))['total'], 19)
        full = await self.call('search_history', query='message')
        self.assertEqual(len(full['items']), 16)
        self.assertEqual((await self.call('analyze_history', keywords=['message']))['messages'], 19)
        self.assertFalse((await self.call('index_status', server=restricted))['current'])
        self.assertEqual((await self.call('sync_index', server=restricted))['total'], 1)
        result = await self.call('search_history', server=restricted, query='message')
        self.assertFalse(result['cached'])
        self.assertEqual([row['session_id'] for row in result['items']], ['friend'])
        stats = await self.call('analyze_history', server=restricted, keywords=['message'])
        self.assertEqual((stats['messages'], stats['matched']), (1, 1))
        with self.assertRaises(ToolError):
            await self.call('search_history', server=restricted, query='message', session_ids=[SESSION])
        self.assertEqual(await self.call('search_history', query='message'), dict(full, cached=True))
        self.assertEqual(len(list((self.root/'mcp-cache').glob('*/history.sqlite'))), 2)

    async def test_same_size_update_preserving_mtime_drops_old_hits(self):
        original = await self.call('sync_index')
        self.assertTrue((await self.call('search_history', query='message 0'))['items'])
        before = self.shard.stat()
        with closing(sqlite3.connect(self.shard)) as db, db:
            db.execute(f'UPDATE "{self.table}" SET message_content=? WHERE local_id=1', ('changed 0',))
        os.utime(self.shard, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(before.st_size, self.shard.stat().st_size)
        fresh = await self.call('search_history', query='message 0')
        self.assertNotEqual(fresh['revision'], original['revision'])
        self.assertFalse(fresh['cached'])
        self.assertEqual(fresh['items'], [])
        self.assertEqual(len((await self.call('search_history', query='changed 0'))['items']), 1)

    async def test_fractional_times_match_on_both_sides_of_index_build(self):
        with closing(sqlite3.connect(self.shard)) as db, db:
            db.execute(f'UPDATE "{self.table}" SET create_time=1800028799.75 WHERE local_id=1')
        for indexed in (False, True):
            if indexed:
                await self.call('sync_index')
            point = '2027-01-15T23:59:59.750+08:00'
            match = await self.call('search_history', query='message', start=point, end=point)
            self.assertEqual(match['indexed'], indexed)
            self.assertEqual([v['message_id'] for v in match['items']], ['1'])
            stats = await self.call('analyze_history', start=point, end='2027-01-15', keywords=['message'])
            self.assertEqual(stats['matched'], 1)

    async def test_in_place_changes_invalidate_queries_and_old_revision(self):
        initial = await self.call('sync_index')
        self.assertEqual((await self.call('search_history', query='新增内容'))['items'], [])
        self.assertEqual((await self.call('analyze_history', keywords=['message']))['matched'], 15)
        stamp = self.shard.stat().st_mtime + 10
        with closing(sqlite3.connect(self.shard)) as db, db:
            db.execute(f'UPDATE "{self.table}" SET message_content=? WHERE local_id=1', ('新增内容',))
            db.execute(f'DELETE FROM "{self.table}" WHERE local_id=3')
        os.utime(self.shard, (stamp, stamp))
        changed = await self.call('index_status')
        self.assertNotEqual(changed['revision'], initial['revision'])
        self.assertFalse(changed['current'])
        self.assertEqual(changed['cached_queries'], 0)
        with self.assertRaises(ToolError):
            await self.call('sync_index', revision=initial['revision'])
        result = await self.call('search_history', query='新增内容')
        self.assertTrue(result['indexed'])
        self.assertFalse(result['cached'])
        self.assertEqual([row['message_id'] for row in result['items']], ['1'])
        stats = await self.call('analyze_history', keywords=['message'])
        self.assertEqual((stats['messages'], stats['matched']), (17, 13))
        self.assertTrue((await self.call('index_status'))['current'])
        self.assertEqual((await self.call('sync_index'))['reused'], 17)

    async def assert_fallback(self):
        for tool, args in [('search_history', {'query': 'message'}),
                           ('analyze_history', {'keywords': ['message']})]:
            result = await self.call(tool, **args)
            self.assertFalse(result['indexed'])
            self.assertFalse(result['cached'])
            self.assertTrue(result['cache_warning'])
            self.assertEqual(len(result['items']) if tool == 'search_history' else result['matched'], 15)

    async def test_switched_account_rolls_back_unpublished_index(self):
        original = self.service.library
        other = fixture(self.root.parent/'replacement', count=4)
        sync = mcp_index.sync

        def switch_after_read(*args):
            stats = sync(*args)
            self.service.library = self.service.config['library'] = other
            self.service.save()
            return stats

        with patch.object(mcp_index, 'sync', switch_after_read):
            with self.assertRaisesRegex(ToolError, '快照'):
                await self.call('sync_index')
        self.assertFalse((await self.call('index_status'))['indexed'])
        self.assertEqual((await self.call('analyze_history'))['messages'], 4)
        self.service.library = self.service.config['library'] = original
        self.service.save()
        self.assertFalse((await self.call('index_status'))['indexed'])
        self.assertEqual((await self.call('sync_index'))['added'], 18)

    async def test_missing_fts_and_database_cap_do_not_break_direct_queries(self):
        with patch.object(mcp_cache, 'MAX_BYTES', 4096):
            with self.assertRaises(ToolError):
                await self.call('sync_index')
            await self.assert_fallback()
        with patch.object(mcp_index, 'sync', side_effect=sqlite3.OperationalError('no such module: fts5')):
            with self.assertRaisesRegex(ToolError, '全文检索'):
                await self.call('sync_index')
            result = await self.call('search_history', query='压缩关键词')
            self.assertEqual(len(result['items']), 1)
            self.assertFalse(result['indexed'])
        self.assertEqual((await self.call('sync_index'))['added'], 18)

    async def test_cache_write_failure_does_not_repeat_query_or_release_stale_content(self):
        from core import mcp_history
        with patch.object(mcp_cache, 'store', side_effect=sqlite3.OperationalError('disk full')), \
                patch.object(mcp_history, 'search', wraps=mcp_history.search) as search:
            answer = await self.call('search_history', query='message')
            self.assertEqual(len(answer['items']), 15)
            self.assertTrue(answer['cache_warning'])
            search.assert_called_once()
        self.assertEqual((await self.call('index_status'))['cached_queries'], 0)

        def fail_after_switch(*args):
            self.service.library = self.service.config['library'] = fixture(self.root.parent/'other', count=5)
            self.service.save()
            raise sqlite3.OperationalError('disk full')

        with patch.object(mcp_cache, 'store', fail_after_switch), self.assertRaisesRegex(ToolError, '快照'):
            await self.call('search_history', query='message')

    async def test_busy_or_low_disk_uses_snapshot_without_stale_results(self):
        await self.call('sync_index')
        await self.call('search_history', query='message')
        with storage.mcp_lock(self.root):
            await self.assert_fallback()
            with self.assertRaises(ToolError):
                await self.call('sync_index')
        with patch.object(mcp_cache, 'RESERVE', 2**63):
            await self.assert_fallback()
        self.assertTrue((await self.call('search_history', query='message'))['cached'])

    async def test_damaged_index_and_invalid_database_fall_back_until_cleanup(self):
        await self.call('sync_index')
        path = self.cache_file()
        await self.call('search_history', query='message')
        await self.call('analyze_history', keywords=['message'])
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE results SET payload='null'")
        await self.assert_fallback()
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('DELETE FROM results')
            db.execute('DROP TABLE ix_terms')
        for name in ('index_status', 'sync_index'):
            with self.assertRaises(ToolError):
                await self.call(name)
        await self.assert_fallback()
        path.write_bytes(b'not a database')
        await self.assert_fallback()
        self.storage_job()
        self.assertEqual((await self.call('sync_index'))['total'], 18)

    async def test_append_reuses_existing_rows(self):
        await self.call('sync_index')
        stamp = self.shard.stat().st_mtime + 10
        with closing(sqlite3.connect(self.shard)) as db, db:
            db.execute(f'INSERT INTO "{self.table}" VALUES (?,?,?,?,?,?,?,?,?)',
                       (19, '19', 1, 18, 1, 1800000005, '新消息', None, None))
        os.utime(self.shard, (stamp, stamp))
        result = await self.call('sync_index')
        self.assertEqual((result['added'], result['reused'], result['total']), (1, 18, 19))
        self.assertEqual((await self.call('search_history', query='新消息'))['items'][0]['message_id'], '19')

    async def test_result_limit_only_evicts_old_queries(self):
        with patch.object(mcp_cache, 'MAX_RESULTS', 2):
            for term in ('message', '压缩关键词', '特殊字符'):
                result = await self.call('search_history', query=term)
                self.assertFalse(result['cached'])
                self.assertFalse(result['indexed'])
            self.assertEqual((await self.call('index_status'))['cached_queries'], 2)
            self.assertTrue((await self.call('search_history', query='特殊字符'))['cached'])
            self.assertFalse((await self.call('search_history', query='message'))['cached'])
        self.assertEqual((await self.call('sync_index'))['total'], 18)
        self.assertEqual((await self.call('index_status'))['cached_queries'], 0)


if __name__ == '__main__':
    unittest.main()
