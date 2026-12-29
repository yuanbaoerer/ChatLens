"""Exercise the real stdio transport against a synthetic local snapshot."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager, closing
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tests.test_core import SESSION, fixture
from wx4.reader import Wx4Data


class McpServerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root=Path(directory.name)
        self.config=self.root/'config.json'
        self.select(fixture(self.root/'snapshot', count=18))

    def select(self,library):
        self.config.write_text(json.dumps({'library':library},ensure_ascii=False),encoding='utf-8')

    def add_friend(self):
        # Match the group's first four rows by timestamp, id and shard.
        group=Wx4Data.msg_table_for(SESSION)
        friend=Wx4Data.msg_table_for('friend')
        for path in (self.root/'snapshot/message').glob('message_*.db'):
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(f'CREATE TABLE "{friend}" AS SELECT * FROM "{group}" WHERE local_id<=4')
                db.execute(f"""UPDATE "{friend}" SET message_content='message 报价 报价' ||
                               CASE WHEN local_id<=2 THEN ' 预算' ELSE '' END""")

    async def read(self,client,tool,**params):
        result=await client.call_tool(tool,params)
        self.assertFalse(result.isError,result)
        return result.structuredContent

    def parameters(self,*args):
        binary=os.environ.get('MOECT_TEST_MCP_EXE')
        entry=Path(__file__).resolve().parents[1]/'mcp_server.py'
        return StdioServerParameters(command=binary or sys.executable,
            args=[*([str(entry)] if not binary else []),'--data-dir',str(self.root),*args])

    @asynccontextmanager
    async def connect(self,*args):
        with (self.root/'stderr.log').open('w+',encoding='utf-8') as log:
            async with stdio_client(self.parameters(*args),errlog=log) as (reader,writer), ClientSession(reader,writer) as client:
                await client.initialize()
                yield client
            log.seek(0)
            self.assertNotIn('Traceback',log.read())

    async def test_lists_searches_and_pages_without_writing_snapshot_settings(self):
        contents=self.config.read_bytes()
        async with self.connect() as client:
            tools=(await client.list_tools()).tools
            self.assertEqual({tool.name for tool in tools},
                             {'list_conversations','read_messages','history_status','search_history','analyze_history',
                              'refresh_history','sync_index','index_status'})
            self.assertEqual({tool.name for tool in tools if not tool.annotations.readOnlyHint},
                             {'refresh_history','sync_index'})
            self.assertFalse(any(tool.annotations.openWorldHint or tool.annotations.destructiveHint for tool in tools))

            listing=await client.call_tool('list_conversations',{'query':'测试群'})
            self.assertFalse(listing.isError,listing)
            self.assertEqual(listing.structuredContent['conversations'][0]['session_id'],SESSION)
            revision=listing.structuredContent['revision']
            self.assertTrue(revision)

            seen=[]
            cursor=None
            while True:
                page=await client.call_tool('read_messages',{'session_id':SESSION,'cursor':cursor,'limit':5})
                self.assertFalse(page.isError,page)
                rows=page.structuredContent['messages']
                self.assertEqual(sorted(row['time'] for row in rows),[row['time'] for row in rows])
                self.assertEqual(page.structuredContent['revision'],revision)
                self.assertEqual(set(rows[0]),{'message_id','time','sender','kind','text','text_truncated','direction'})
                for row in rows:
                    self.assertEqual(row['direction'],'outgoing' if int(row['message_id'])%3==1 else 'incoming')
                seen.extend(row['message_id'] for row in rows)
                cursor=page.structuredContent['next_cursor']
                if not cursor:
                    break
                self.assertLess(len(seen),18)
            self.assertEqual(sorted(map(int,seen)),list(range(1,19)))

            search=await client.call_tool('read_messages',{'session_id':SESSION,'query':'压缩关键词',
                'start':'2027-01-15T16:00:03+08:00','end':'2027-01-15T08:00:03Z'})
            self.assertFalse(search.isError,search)
            self.assertEqual([row['text'] for row in search.structuredContent['messages']],['压缩关键词'])

            page=await client.call_tool('read_messages',{'session_id':SESSION,'limit':3})
            invalid=await client.call_tool('read_messages',{'session_id':SESSION,'query':'different',
                'cursor':page.structuredContent['next_cursor']})
            self.assertTrue(invalid.isError)
        self.assertEqual(self.config.read_bytes(),contents)

    async def test_refresh_and_index_over_stdio(self):
        async with self.connect() as client:
            before=await self.read(client,'history_status')
            result=await self.read(client,'refresh_history',revision=before['revision'])
            self.assertFalse(result['updated'])
            self.assertFalse((self.root/'mcp-cache').exists())
            self.assertFalse((await self.read(client,'index_status'))['indexed'])
            self.assertEqual((await self.read(client,'sync_index'))['total'],18)
            args=dict(query='新增消息')
            self.assertFalse((await self.read(client,'search_history',**args))['items'])
            self.assertTrue((await self.read(client,'search_history',**args))['cached'])
            table=Wx4Data.msg_table_for(SESSION)
            with closing(sqlite3.connect(self.root/'snapshot/message/message_0.db')) as db, db:
                db.execute(f'UPDATE "{table}" SET message_content=? WHERE local_id=1',('新增消息',))
            updated=await self.read(client,'refresh_history',revision=before['revision'])
            self.assertTrue(updated['updated'])
            self.assertTrue(updated['indexed'])
            self.assertEqual(updated['index']['total'],18)
            self.assertEqual((await self.read(client,'index_status'))['cached_queries'],0)
            fresh=await self.read(client,'search_history',revision=updated['revision'],**args)
            self.assertFalse(fresh['cached'])
            self.assertEqual(len(fresh['items']),1)
            self.select(fixture(self.root/'different',count=4))
            self.assertTrue((await client.call_tool('refresh_history',{'revision':updated['revision']})).isError)

    async def test_explicit_scope_blocks_other_conversations(self):
        async with self.connect('--session','another-session') as client:
            listing=await client.call_tool('list_conversations')
            self.assertFalse(listing.isError,listing)
            self.assertEqual(listing.structuredContent['conversations'],[])
            found=await client.call_tool('read_messages',{'session_id':SESSION})
            self.assertTrue(found.isError)
            self.assertIn('未授权',found.content[0].text)

    async def test_cross_session_search_uses_stable_ties_and_body_only(self):
        self.add_friend()
        async with self.connect() as client:
            first=await self.read(client,'search_history',query='MESSAGE',limit=3)
            self.assertTrue(first['next_cursor'])
            for changed in ({'query':'报价'}, {'direction':'incoming'}, {'session_ids':['friend']}):
                args={'query':'MESSAGE','cursor':first['next_cursor'],**changed}
                self.assertTrue((await client.call_tool('search_history',args)).isError)
            rows=list(first['items'])
            cursor=first['next_cursor']
            while cursor:
                page=await self.read(client,'search_history',query='MESSAGE',cursor=cursor,
                                     revision=first['revision'],limit=3)
                self.assertTrue(page['items'])
                rows.extend(page['items'])
                self.assertLessEqual(len(rows),19)
                cursor=page['next_cursor']
            expected=[(SESSION,str(i)) for i in range(1,19) if i not in (9,11,13)]
            expected.extend(('friend',str(i)) for i in range(1,5))
            self.assertCountEqual([(r['session_id'],r['message_id']) for r in rows],expected)
            self.assertEqual([r['time'] for r in rows],sorted((r['time'] for r in rows),reverse=True))
            self.assertEqual((await self.read(client,'search_history',query='同事'))['items'],[])
            hits=await self.read(client,'search_history',query='报价',category='friend',direction='incoming',
                                 start='2027-01-15T16:00:00+08:00',end='2027-01-15T08:00:00Z')
            self.assertCountEqual([row['message_id'] for row in hits['items']],['2','3'])
            self.assertTrue(all('报价' in row['excerpt'] for row in hits['items']))

    async def test_analysis_counts_messages_once_and_limits_only_output(self):
        self.add_friend()
        async with self.connect() as client:
            report=await self.read(client,'analyze_history',keywords=['message','报价','预算'],top=1,samples=2)
            self.assertEqual((report['sessions_scanned'],report['sessions_matched'],report['omitted']),(2,2,1))
            self.assertEqual((report['messages'],report['matched']),(22,19))
            self.assertEqual(report['by_keyword'],{'message':19,'报价':4,'预算':2})
            group,=report['top_sessions']
            self.assertEqual((group['session_id'],group['messages'],group['matched']),(SESSION,18,15))
            self.assertEqual({sample['message_id'] for sample in group['samples']},{'17','18'})
            stats=await self.read(client,'analyze_history',category='group',direction='outgoing',
                                  start='2027-01-15',end='2027-01-15T08:00:00Z')
            self.assertEqual((stats['messages'],stats['matched']),(2,2))
            for invalid in ({'samples':1},{'keywords':['A','a']},{'keywords':[' ']},
                            {'session_ids':[]},{'session_ids':['friend','missing']},
                            {'start':'2027-02-01','end':'2027-01-01'}):
                with self.subTest(invalid=invalid):
                    self.assertTrue((await client.call_tool('analyze_history',invalid)).isError)

    async def test_batch_scope_never_expands_beyond_authorization(self):
        self.add_friend()
        async with self.connect('--session','friend') as client:
            for tool,args in [('search_history',{'query':'message'}),('analyze_history',{})]:
                result=await self.read(client,tool,**args)
                self.assertNotIn(SESSION,json.dumps(result))
                if tool=='search_history':
                    self.assertEqual(len(result['items']),4)
                else:
                    self.assertEqual((result['sessions_scanned'],result['messages']),(1,4))
                denied=await client.call_tool(tool,{**args,'session_ids':['friend',SESSION]})
                self.assertTrue(denied.isError)

    async def test_revision_guards_all_reads_and_incomplete_snapshots(self):
        async with self.connect() as client:
            status=await self.read(client,'history_status')
            self.assertEqual(status['source'],'backup')
            self.assertIn('imported_at',status)
            revision=status['revision']
            calls=[('list_conversations',{}),('read_messages',{'session_id':SESSION}),
                   ('analyze_history',{}),('search_history',{'query':'message','limit':1})]
            pages={tool:await self.read(client,tool,revision=revision,**args) for tool,args in calls}
            self.assertEqual({page['revision'] for page in pages.values()},{revision})
            cursor=pages['search_history']['next_cursor']
            self.assertTrue(cursor)
            library=fixture(self.root/'replacement',count=4)
            self.select(library)
            self.assertNotEqual((await self.read(client,'history_status'))['revision'],revision)
            self.assertTrue((await client.call_tool('search_history',{'query':'message','cursor':cursor})).isError)
            for tool,args in calls:
                self.assertTrue((await client.call_tool(tool,{**args,'revision':revision})).isError)
            self.select(dict(library,excluded_shards=['message/message_1.db']))
            self.assertFalse((await self.read(client,'history_status'))['complete'])
            for tool,args in calls:
                self.assertTrue((await client.call_tool(tool,args)).isError)

    async def test_search_paging_preserves_odd_timestamps_and_snapshot_replacements(self):
        self.add_friend()
        times = [None, None, None, -1, 0, 0, 1.5, 4102444800, 'bad', b'bad']
        folder = self.root/'snapshot/message'
        table = Wx4Data.msg_table_for(SESSION)
        for path in folder.glob('message_*.db'):
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(f'DELETE FROM "{table}" WHERE local_id > 10')
                db.executemany(f'UPDATE "{table}" SET create_time=?, message_content=? WHERE local_id=?',
                               [(stamp, 'message', i) for i, stamp in enumerate(times, 1)])
        async with self.connect() as client:
            params = dict(query='message', limit=1)
            found = []
            for _ in range(15):
                page = await self.read(client, 'search_history', **params)
                found.extend((item['session_id'], item['message_id']) for item in page['items'])
                if not page['next_cursor']:
                    break
                params['cursor'] = page['next_cursor']
            self.assertCountEqual(found, [(SESSION, str(i)) for i in range(1,11)] +
                                        [('friend', str(i)) for i in range(1,5)])
            with closing(sqlite3.connect(folder/'message_0.db')) as db, db:
                db.execute(f'DELETE FROM "{table}" WHERE local_id=1')
            response = await client.call_tool('analyze_history', {'revision':page['revision']})
            self.assertTrue(response.isError)

    async def test_unknown_owner_and_long_unicode_excerpt(self):
        library = json.loads(self.config.read_text(encoding='utf-8'))['library']
        self.select(dict(library, wxid=''))
        with closing(sqlite3.connect(self.root/'snapshot/message/message_0.db')) as db, db:
            table = Wx4Data.msg_table_for(SESSION)
            db.execute(f'UPDATE "{table}" SET message_content=? WHERE local_id=1', ('ß'*900+'审批通过',))
        async with self.connect() as client:
            self.assertFalse((await self.read(client, 'history_status'))['owner_known'])
            result = await self.read(client, 'search_history', query='审批通过')
            self.assertEqual(result['items'][0]['direction'], 'unknown')
            self.assertIn('审批通过', result['items'][0]['excerpt'])
            for tool, args in [('analyze_history', {}), ('search_history', {'query':'审批'})]:
                self.assertTrue((await client.call_tool(tool, dict(args, direction='outgoing'))).isError)

    def test_mid_request_snapshot_change_is_rejected(self):
        from mcp.server.fastmcp.exceptions import ToolError
        from mcp_server import open_snapshot

        replacement = fixture(self.root/'replacement', count=5)
        with self.assertRaisesRegex(ToolError, '快照'):
            with open_snapshot(self.config) as (_, archive):
                self.assertEqual(archive.message_count(SESSION, {}), 18)
                self.select(replacement)

    async def test_empty_snapshot_and_system_directions(self):
        with closing(sqlite3.connect(self.root/'snapshot/message/message_0.db')) as db, db:
            table = Wx4Data.msg_table_for(SESSION)
            db.execute(f'UPDATE "{table}" SET local_type=10000, message_content=? WHERE local_id=1', ('入群通知',))
            db.execute(f'UPDATE "{table}" SET real_sender_id=NULL WHERE local_id=3')
        async with self.connect() as client:
            system = await self.read(client, 'analyze_history', direction='system')
            self.assertEqual(system['matched'], 1)
            unknown = await self.read(client, 'search_history', direction='unknown', query='message')
            self.assertEqual([r['message_id'] for r in unknown['items']], ['3'])
            folder = self.root/'empty'
            folder.mkdir()
            self.select({'root':str(folder)})
            self.assertTrue((await client.call_tool('history_status')).isError)
