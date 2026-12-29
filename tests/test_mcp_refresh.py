"""Exercise the local notification and publication path without connecting to an account."""
import asyncio
import tempfile
import unittest
from pathlib import Path

from mcp.server.fastmcp.exceptions import ToolError

from core import mcp_refresh
from core.service import Service
from mcp_server import create_server
from tests.test_core import SESSION, fixture


class RefreshTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.service = Service(Path(__file__).resolve().parents[1]/'ui', self.root/'state', desktop=True)
        self.addCleanup(self.service.shutdown)
        self.server = create_server(self.service.root)
        self.file = self.service.root/mcp_refresh.NOTICE
        self.publish('initial', 2)

    def publish(self, folder, count, account='one'):
        lib = dict(fixture(self.root/folder, count=count), account_dir=str(self.root/account))
        self.service.library = self.service.config['library'] = lib
        self.service.save()

    async def begin(self):
        task = asyncio.create_task(self.server.call_tool('refresh_history', {'timeout':5}))
        for _ in range(50):
            if task.done():
                self.fail(str(task.result()))
            if self.service.state()['mcp_refresh_request']:
                return task
            await asyncio.sleep(0.02)
        self.fail('No desktop notice')

    async def test_wait_for_same_account_only_and_sync_existing_index(self):
        _, first = await self.server.call_tool('sync_index', {})
        task = await self.begin()
        self.assertNotIn(str(self.root), self.file.read_text())
        self.assertFalse(self.service.config['tasks'])
        with self.assertRaisesRegex(ToolError, '已有刷新请求'):
            await self.server.call_tool('refresh_history', {})
        self.service.save()
        await asyncio.sleep(0.4)
        self.assertFalse(task.done())
        self.publish('second', 3)
        _, result = await task
        self.assertTrue(result['updated'])
        self.assertNotEqual(first['revision'], result['revision'])
        self.assertEqual(result['index']['total'], 3)
        self.assertFalse(self.file.exists())
        self.assertIsNone(self.service.state()['mcp_refresh_request'])

    async def test_account_change_partial_and_failed_task_never_succeed(self):
        task = await self.begin()
        self.publish('other', 4, 'two')
        with self.assertRaisesRegex(ToolError, '切换'):
            await task
        task = await self.begin()
        self.service.config['tasks'].append(dict(kind='connect', status='failed', id='synthetic'))
        self.service.save()
        with self.assertRaisesRegex(ToolError, '未完成刷新'):
            await task
        self.service.config['tasks'].clear()
        task = await self.begin()
        self.publish('third', 5, 'two')
        self.service.library['excluded_shards'] = ['message/message_1.db']
        self.service.save()
        with self.assertRaisesRegex(ToolError, '部分'):
            await task
        self.assertFalse(self.file.exists())

    async def test_stopped_desktop_limited_scope_timeout_and_cancellation(self):
        restricted = create_server(self.service.root, frozenset({SESSION}))
        _, result = await restricted.call_tool('refresh_history', {})
        self.assertFalse(result['updated'])
        self.assertFalse(self.file.exists())
        task = await self.begin()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(self.file.exists())
        with self.assertRaisesRegex(ToolError, '超时'):
            await self.server.call_tool('refresh_history', {'timeout':1})
        self.assertFalse(self.file.exists())
        self.service._config_file.close()
        with self.assertRaisesRegex(ToolError, '桌面窗口'):
            await self.server.call_tool('refresh_history', {})
        self.assertFalse(self.file.exists())
