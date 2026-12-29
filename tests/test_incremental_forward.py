"""Round-trip attachment repairs inside forwarded chats on synthetic local data."""
import hashlib
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from xml.sax.saxutils import escape

from core import incremental, incremental_json
from tests import test_incremental as single, test_incremental_json as documents, test_media_updates as media


def record(contents):
    return f'<recordinfo><datalist>{contents}</datalist></recordinfo>'


def image(key):
    return f'<dataitem datatype="2"><fullmd5>{key*32}</fullmd5></dataitem>'


def legacy_flags(entry):
    # Older exporters only considered top-level attachments when writing gap flags.
    index = entry.parent/'index.html'
    raw = index.read_bytes()
    if entry == index:
        head, _, body = raw.partition(incremental.MARK)[0].decode().partition('const manifest=')
        view, end = json.JSONDecoder().raw_decode(body)
        chunk, = view['chunks']
        chunk['gaps'] = False
        rows = media.archive_rows(entry)
        rows[-1]['forward'].pop('gaps', None)
        content = json.dumps(rows, ensure_ascii=False).encode()
        (entry.parent/chunk['file']).write_bytes(b'window.__wxChunk=' + content + b';')
        info = view['incremental']
        info.pop('nested_gaps', None)
        info['groups'][''], info['stamps'][''] = incremental.fingerprint(entry.parent, lambda: None)
        page = (head + 'const manifest=' + json.dumps(view, ensure_ascii=False) + body[end:]).encode()
        index.write_bytes(page + incremental.MARK + hashlib.sha256(page).hexdigest().encode() + b' -->')
    else:
        entries, _ = incremental_json.directory(index, raw)
        state = entries[0][2]
        state['incremental'].pop('nested_gaps', None)
        state['gaps'] = False
        index.write_bytes(incremental_json.seal(raw.partition(incremental_json.MARK)[0], [state]))


class ForwardRepairTests(unittest.TestCase):
    run_job = single.IncrementalExportTests.run_job
    export = single.IncrementalExportTests.export
    start = single.IncrementalExportTests.start
    add = single.IncrementalExportTests.add
    preview = single.IncrementalExportTests.preview
    rejected = single.IncrementalExportTests.rejected
    read = documents.JsonIncrementalTests.read

    def setUp(self):
        media.MediaUpdateTests.setUp(self)
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute(f'DELETE FROM "{self.table}" WHERE local_id>=10')
        self.original, self.direct, self.nested = [self.images/(key*32+'_h.png') for key in 'def']
        self.original.write_bytes(media.png(10))

    def add_forward(self, body=None):
        body = body or (image('d') + '<dataitem datatype="1"><datadesc>正文[微笑]</datadesc></dataitem>' + image('e')
                        + '<dataitem datatype="17"><recorditem>' + escape(record(image('f'))) + '</recorditem></dataitem>')
        self.add(16, '<msg><appmsg><type>19</type><title>转发</title><recorditem><![CDATA['
                 + record(body) + ']]></recorditem></appmsg></msg>', 49)

    def check_image(self, folder, row, size):
        self.assertNotIn('resource_status', row)
        self.assertNotIn('resource_notice', row)
        resource, = row['resources']
        self.assertEqual((resource['role'], resource['status']), ('main', 'available'))
        self.assertEqual((folder/resource['path']).read_bytes(), media.png(size))

    def check_forward(self, entry):
        folder = entry.parent
        if entry.suffix == '.html':
            links = media.archive_rows(entry)[-1]['forward']
            page = folder/links['html']
            first, text, direct, nested = media.archive_rows(page)
            self.assertEqual(text['text'], '正文[微笑]')
            self.assertIn('[微笑]', (page.parent/'builtin-faces.js').read_text('utf8'))
            self.assertTrue(any((page.parent/'builtin-faces').glob('*.png')))
            self.check_image(page.parent, first, 10)
            self.check_image(page.parent, direct, 18)
            subpage = page.parent/nested['forward']['html']
            self.check_image(subpage.parent, media.archive_rows(subpage)[0], 26)
            sidecar = folder/links['json']
            rows = json.loads(sidecar.read_text('utf8'))['messages']
            plain = (folder/links['txt']).read_text('utf8')
            self.assertIn('正文[微笑]', plain)
            self.assertNotIn('本机未找到', plain)
            folder = sidecar.parent
        else:
            rows = self.read(entry)[1][-1]['forward']['messages']
        first, text, direct, nested = rows
        self.assertEqual(text['text'], '正文[微笑]')
        self.check_image(folder, first, 10)
        self.check_image(folder, direct, 18)
        self.check_image(folder, nested['forward']['messages'][0], 26)

    def test_legacy_forward_repairs_preserve_old_media_and_all_views(self):
        self.add_forward()
        jobs = [self.export(format=fmt, includeAvatars=False) for fmt in ('html', 'json', 'jsonl')]
        self.original.unlink()
        self.direct.write_bytes(media.png(18))
        self.nested.write_bytes(media.png(26))
        for job in jobs:
            with self.subTest(fmt=job['format']):
                self.assertEqual(job['resource_summary']['missing'], 2)
                entry = self.service.task_file(job['id'])
                legacy_flags(entry)
                before = single.files(entry.parent)
                preview = self.preview(job)
                self.assertEqual(single.files(entry.parent), before)
                self.assertEqual((preview['added'], preview['repaired']), (0, 2))
                updated = self.start(preview)
                self.assertEqual(updated['status'], 'completed', updated['detail'])
                self.assertEqual((updated['count'], updated['added'], updated['repaired']), (3, 0, 2))
                summary = updated['resource_summary']
                self.assertEqual((summary['available'], summary['missing']), (3, 0))
                for name, data in before.items():
                    if name not in (Path('index.html'), Path(entry.name)):
                        self.assertEqual((entry.parent/name).read_bytes(), data)
                self.check_forward(entry)
                self.assertEqual(self.preview(updated)['choices'], [])

    def test_old_gaps_survive_an_append_and_identical_child_ids_do_not_swap_files(self):
        names = ('列表.pdf', '报表.pdf')
        self.add_forward(''.join(f'<dataitem datatype="8"><datatitle>{name}</datatitle>'
                                 '<fromnewmsgid>88</fromnewmsgid></dataitem>' for name in names))
        jobs = [self.export(format=fmt, includeAvatars=False) for fmt in ('html', 'json', 'jsonl')]
        self.add(17, '新增消息')
        updated = []
        for job in jobs:
            entry = self.service.task_file(job['id'])
            legacy_flags(entry)
            preview = self.preview(job)
            self.assertEqual((preview['added'], preview['repaired']), (1, 0))
            appended = self.start(preview)
            self.assertEqual(appended['status'], 'completed', appended['detail'])
            updated.append((appended, entry))
        for name in names:
            (self.account/'msg/file'/name).write_bytes(name.encode())
        for job, entry in updated:
            with self.subTest(fmt=job['format']):
                result = self.start(self.preview(job))
                self.assertEqual(result['status'], 'completed', result['detail'])
                self.assertEqual((result['added'], result['repaired']), (0, 2))
                if entry.suffix == '.html':
                    entry = entry.parent/media.archive_rows(entry)[-2]['forward']['html']
                    rows = media.archive_rows(entry)
                else:
                    rows = self.read(entry)[1][-2]['forward']['messages']
                self.assertEqual([(entry.parent/m['resources'][0]['path']).read_bytes() for m in rows],
                                 [name.encode() for name in names])

    def test_staged_repair_rejects_stale_preview_and_keeps_nested_gap(self):
        initial = self.export(includeAvatars=False)
        self.add_forward()
        job = self.start(self.preview(initial))
        self.assertEqual(job['status'], 'completed', job['detail'])
        entry = self.service.task_file(job['id'])
        self.original.unlink()
        self.direct.write_bytes(media.png(18))
        preview = self.preview(job)
        self.assertEqual(preview['repaired'], 1)
        first = self.start(preview)
        self.assertEqual(first['status'], 'completed', first['detail'])
        self.assertEqual((first['repaired'], first['resource_summary']['missing']), (1, 1))
        before = single.files(entry.parent)
        self.direct.unlink()
        self.nested.write_bytes(media.png(35))
        stale = self.preview(first)
        self.assertEqual(stale['repaired'], 1)
        self.nested.write_bytes(media.png(26))
        self.rejected(stale)
        self.assertEqual(single.files(entry.parent), before)
        final = self.start(self.preview(first))
        self.assertEqual(final['status'], 'completed', final['detail'])
        self.assertEqual((final['repaired'], final['resource_summary']['missing']), (1, 0))
        self.check_forward(entry)
