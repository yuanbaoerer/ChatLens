"""Forwarded attachments cached under their original conversation."""
import hashlib
import io
import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from PIL import Image

from core.data import Archive
from core.incremental_media import gap
from core.resources import BatchMediaIndex, ResourceStore, media_index_rows
from tests import test_incremental_forward as forwards, test_media_updates as media
from tests.test_core import SESSION
from wx4 import WECHAT_TIME_ZONE
from wx4.forward import record_directory


PDF = b'%PDF-1.4 synthetic data'
DIGEST = hashlib.md5(PDF, usedforsecurity=False).hexdigest()


class ForwardResourceTests(unittest.TestCase):
    setUp = forwards.ForwardRepairTests.setUp
    run_job = forwards.ForwardRepairTests.run_job
    export = forwards.ForwardRepairTests.export
    add = forwards.ForwardRepairTests.add
    add_forward = forwards.ForwardRepairTests.add_forward
    read = forwards.ForwardRepairTests.read
    preview = forwards.ForwardRepairTests.preview
    start = forwards.ForwardRepairTests.start

    def test_record_directory_reads_only_the_expected_protobuf_field(self):
        token = b'0123456789abcdef'
        self.assertEqual(record_directory(b'\x08\x01\x4a\x12\x0a\x10'+token), token.decode())
        for malformed in (None, b'', b'\x0a\x10'+token, b'\x4a\x12\x0a\x10'+token[:-1],
                          b'\x4a\x12\x0a\x10'+b'../private/path!', b'\x80'*20,
                          b'\x4a\x12\x0a\x10'+token+b'\x00'):
            self.assertEqual(record_directory(malformed), '')

    def record_folder(self, body):
        directory = '0123456789abcdef'
        self.add_forward(body)
        with closing(sqlite3.connect(self.source)) as db, db:
            # PackedInfoData field 9 / field 1 is this forward's cache directory.
            packed = b'\x08\x01\x4a\x12\x0a\x10'+directory.encode()
            db.execute(f'UPDATE "{self.table}" SET packed_info_data=? WHERE local_id=16', (packed,))
        month = datetime.fromtimestamp(1800000015, WECHAT_TIME_ZONE).strftime('%Y-%m')
        return self.images.parents[1]/month/'Rec'/directory

    def cached_record(self):
        filename = 'shared.pdf'
        file = '<dataitem datatype="8"><datatitle>'+filename+'</datatitle></dataitem>'
        inside = forwards.image('7') + file
        folder = self.record_folder('<dataitem datatype="17"><recorditem>'+escape(forwards.record(inside))
                                    +'</recorditem></dataitem>'+file)
        (folder/'Img').mkdir(parents=True)
        (folder/'Img/0_0').write_bytes(media.png(24))
        (folder/'Img/0_0_t').write_bytes(media.png(8))
        for index, content in (('0_1', b'%PDF nested'), ('1', b'%PDF outer')):
            target = folder/'F'/index/filename
            target.parent.mkdir(parents=True)
            target.write_bytes(content)
        return folder

    def document(self):
        folder = self.record_folder('<dataitem datatype="8"><datatitle>report.pdf</datatitle>'
                                    f'<datasize>{len(PDF)}</datasize><fullmd5>{DIGEST}</fullmd5></dataitem>')
        path = folder/'F/0/report.pdf'
        path.parent.mkdir(parents=True)
        return path

    def exported_record(self, job):
        self.assertEqual(job['status'], 'completed', job['detail'])
        entry = self.service.task_file(job['id'])
        page = entry.parent/media.archive_rows(entry)[-1]['forward']['html']
        row, = media.archive_rows(page)
        available = [(r['role'], (page.parent/r['path']).read_bytes()) for r in row['resources']
                     if r['status'] == 'available']
        return row, available

    def test_incomplete_positional_file_falls_back_to_matching_document(self):
        file = self.document()
        (self.images.parent/(DIGEST+'.pdf')).write_bytes(PDF)
        for content in (b'', b'OTHER', b'x'*len(PDF)):
            with self.subTest(size=len(content)):
                file.write_bytes(content)
                _, available = self.exported_record(self.export(includeAvatars=False))
                self.assertEqual(available, [('main', PDF)])

    def test_named_copy_outside_record_requires_verified_content(self):
        self.document()
        # Separate monthly directories can contain distinct files with the same name and size.
        other = self.account/'msg/file/2025-01/report.pdf'
        copy = self.account/'msg/file/2025-02/report.pdf'
        for path in (other, copy):
            path.parent.mkdir(parents=True)
            path.write_bytes(b'x'*len(PDF))
        job = self.export(includeAvatars=False)
        self.assertEqual(self.exported_record(job)[1], [])
        self.assertEqual(self.preview(job)['repaired'], 0)
        copy.write_bytes(PDF)
        preview = self.preview(job)
        self.assertEqual(preview['repaired'], 1)
        self.assertEqual(self.exported_record(self.start(preview))[1], [('main', PDF)])

    def test_positional_document_without_digest_never_uses_a_named_copy(self):
        self.record_folder('<dataitem datatype="8"><datatitle>report.pdf</datatitle></dataitem>')
        (self.account/'msg/file/report.pdf').write_bytes(PDF)
        self.assertEqual(self.exported_record(self.export(includeAvatars=False))[1], [])

    def test_empty_file_stays_repairable_until_download_finishes(self):
        file = self.document()
        file.touch()
        (self.account/'msg/file/report.pdf').write_bytes(b'x'*len(PDF))
        job = self.export(includeAvatars=False)
        row, available = self.exported_record(job)
        self.assertEqual(available, [])
        self.assertTrue(gap(row))
        file.write_bytes(PDF)
        preview = self.preview(job)
        self.assertEqual(preview['repaired'], 1)
        row, available = self.exported_record(self.start(preview))
        self.assertFalse(gap(row))
        self.assertEqual(available, [('main', PDF)])

    def test_bare_digest_file_is_verified_and_keeps_declared_extension(self):
        self.document()
        source = self.images.parent/DIGEST
        source.write_bytes(b'x'*len(PDF))
        job = self.export(includeAvatars=False)
        self.assertEqual(self.exported_record(job)[1], [])
        source.write_bytes(PDF)
        row, available = self.exported_record(self.start(self.preview(job)))
        self.assertEqual(available, [('main', PDF)])
        self.assertTrue(row['resources'][0]['path'].endswith('.pdf'))

    def test_digest_in_another_chat_does_not_match_a_backup(self):
        self.document()
        source = self.account/'msg/attach/original-chat'
        source.mkdir(parents=True)
        (source/(DIGEST+'.bak')).write_bytes(b'x'*len(PDF))
        row, available = self.exported_record(self.export(includeAvatars=False))
        self.assertEqual(available, [])
        self.assertTrue(gap(row))
        (source/(DIGEST+'.pdf')).write_bytes(PDF)
        _, available = self.exported_record(self.export(includeAvatars=False))
        self.assertEqual(available, [('main', PDF)])

    def test_same_size_corrupt_document_stays_missing_during_incremental_preview(self):
        source = self.document()
        job = self.export(includeAvatars=False)
        source.write_bytes(b'x'*len(PDF))
        self.assertEqual(self.preview(job)['repaired'], 0)
        source.write_bytes(PDF)
        _, available = self.exported_record(self.start(self.preview(job)))
        self.assertEqual(available, [('main', PDF)])

    def test_correct_positional_file_with_fullmd5_needs_no_global_lookup(self):
        self.document().write_bytes(PDF)
        with closing(Archive(self.library)) as archive, closing(ResourceStore(
                archive.data, SESSION, self.out)) as store:
            parent = next(m for m in archive.messages(SESSION) if m['local_id']==16)
            child, = store.forward_record(parent)['messages']
            resource, = store.enrich(child)['resources']
            self.assertEqual((self.out/resource['path']).read_bytes(), PDF)
            self.assertFalse(store.forward_indexed)

    def test_legacy_forward_cannot_use_an_unrelated_record_by_name(self):
        self.add_forward('<dataitem datatype="8"><datatitle>report.pdf</datatitle></dataitem>')
        other = self.images.parents[1]/'2025-01/Rec/0123456789abcdef/F/0'
        other.mkdir(parents=True)
        (other/'report.pdf').write_bytes(PDF)
        row, available = self.exported_record(self.export(includeAvatars=False))
        self.assertEqual(available, [])
        self.assertTrue(gap(row))

    def test_video_placeholder_does_not_hide_the_original_chat_copy(self):
        from unittest.mock import patch
        folder = self.record_folder(f'<dataitem datatype="4"><fullmd5>{DIGEST}</fullmd5></dataitem>')
        (folder/'V').mkdir(parents=True)
        (folder/'V/0.mp4').touch()
        original = self.account/'msg/attach/other'/(DIGEST+'.mp4')
        original.parent.mkdir(parents=True)
        original.write_bytes(b'original video fixture')
        with patch('core.resources.MediaCodec.video', side_effect=lambda path, dest: path) as convert:
            _, available = self.exported_record(self.export(includeAvatars=False))
        self.assertEqual(available, [('main', original.read_bytes())])
        self.assertEqual(convert.call_args.args[0], original)

    def test_forward_index_only_keeps_searchable_digest_names(self):
        folder = self.account/'msg/attach/other'
        folder.mkdir(parents=True)
        names = [DIGEST + suffix for suffix in ('.pdf', '.custom', '_h.png', '.thumb.dat', '_t', '')]
        for name in [*names, '0', '0_t', 'other.pdf', DIGEST+'.db', DIGEST+'XYZ.jpg']:
            (folder/name).touch()
        rows = media_index_rows([(folder, -1)], lambda: None, forward=True)
        self.assertCountEqual([name for name, *_ in rows], names)

    def test_positional_only_forward_does_not_scan_other_chats_or_use_text_as_a_digest(self):
        folder = self.record_folder(f'<dataitem datatype="2"><datadesc>{DIGEST}</datadesc></dataitem>')
        (folder/'Img').mkdir(parents=True)
        (folder/'Img/0_t').write_bytes(media.png(9))
        (self.images/(DIGEST+'.png')).write_bytes(media.png(35))
        with closing(Archive(self.library)) as archive, closing(ResourceStore(
                archive.data, SESSION, self.out)) as store:
            parent = next(m for m in archive.messages(SESSION) if m['local_id']==16)
            child, = store.forward_record(parent)['messages']
            self.assertEqual(store._candidates(child), [folder/'Img/0_t'])
            self.assertFalse(store.forward_indexed)

    def test_numeric_image_id_does_not_borrow_another_records_original(self):
        folder = self.record_folder('<dataitem datatype="2" dataid="0"></dataitem>')
        other = folder.parent/('f'*16)/'Img'
        other.mkdir(parents=True)
        (other/'0').write_bytes(media.png(65))
        (folder/'Img').mkdir(parents=True)
        (folder/'Img/0_t').write_bytes(media.png(8))
        row, available = self.exported_record(self.export(includeAvatars=False))
        self.assertEqual(available, [('thumbnail', media.png(8))])
        self.assertTrue(gap(row))

    def test_positional_record_cache_exports_nested_images_and_same_named_files(self):
        self.cached_record()
        for fmt in ('html', 'json', 'jsonl'):
            with self.subTest(format=fmt):
                job = self.export(format=fmt, includeAvatars=False)
                entry = self.service.task_file(job['id'])
                if fmt == 'html':
                    card = media.archive_rows(entry)[-1]['forward']
                    page = entry.parent/card['html']
                    outer = media.archive_rows(page)
                    inner = media.archive_rows(page.parent/outer[0]['forward']['html'])
                    sidecar = json.loads((entry.parent/card['json']).read_text('utf8'))['messages']
                    self.assertEqual(inner[0]['resources'], sidecar[0]['forward']['messages'][0]['resources'])
                else:
                    outer = self.read(entry)[1][-1]['forward']['messages']
                    inner = outer[0]['forward']['messages']
                for row in (*inner, outer[1]):
                    self.assertNotIn('resource_status', row)
                    self.assertNotIn('_forward_cache', row)
                    self.assertEqual(row['resources'][0]['status'], 'available')
                with Image.open(entry.parent/inner[0]['resources'][0]['path']) as image:
                    self.assertEqual(image.size, (24, 24))
                self.assertEqual((entry.parent/inner[1]['resources'][0]['path']).read_bytes(), b'%PDF nested')
                self.assertEqual((entry.parent/outer[1]['resources'][0]['path']).read_bytes(), b'%PDF outer')

    def test_positional_cache_does_not_borrow_another_record_or_follow_path_traversal(self):
        folder = self.cached_record()
        with closing(Archive(self.library)) as archive, closing(ResourceStore(
                archive.data, SESSION, self.out)) as store:
            parent = next(m for m in archive.messages(SESSION) if m['local_id']==16)
            child = store.forward_record(parent)['messages'][0]['forward']['messages'][0]
            self.assertEqual(store._candidates(child), [folder/'Img/0_0', folder/'Img/0_0_t'])
            unrelated = dict(child, _forward_cache=dict(child['_forward_cache'], directory='f'*16))
            self.assertEqual(store._candidates(unrelated), [])
            for field, value in (('directory','../0123456789abcdef'), ('month','../../2027-01'), ('index','../../0_0')):
                bad = dict(child, _forward_cache=dict(child['_forward_cache'], **{field:value}))
                self.assertEqual(store._candidates(bad), [])
            document = store.forward_record(parent)['messages'][1]
            self.assertEqual(store._candidates(document), [folder/'F/1/shared.pdf'])
            bad = dict(document, extra={'filename':'../../shared.pdf'})
            self.assertEqual(store._candidates(bad), [])

    def test_downloaded_positional_resources_repair_existing_forward_pages(self):
        folder = self.cached_record()
        image, document = folder/'Img/0_0', folder/'F/0_1/shared.pdf'
        image.unlink();document.unlink()
        job = self.export(includeAvatars=False)
        image.write_bytes(media.png(24));document.write_bytes(b'%PDF nested')
        preview = self.preview(job)
        self.assertEqual(preview['repaired'], 2)
        updated = self.start(preview)
        self.assertEqual(updated['status'], 'completed', updated['detail'])
        entry = self.service.task_file(updated['id'])
        card = media.archive_rows(entry)[-1]['forward']
        page = entry.parent/card['html']
        outer = media.archive_rows(page)
        inner = media.archive_rows(page.parent/outer[0]['forward']['html'])
        for row in inner:
            self.assertNotIn('resource_status', row)
            self.assertTrue((page.parent/row['resources'][0]['path']).is_file())

    def test_nested_images_and_documents_from_original_chat_are_portable(self):
        folder = self.account/'msg/attach/original-chat/2026-10'
        folder.mkdir(parents=True)
        image = io.BytesIO()
        Image.new('RGB', (12, 12), 'blue').save(image, 'BMP')
        (folder/('1'*32+'.bmp')).write_bytes(image.getvalue())
        document = b'%PDF-1.4 forwarded document'
        digest = hashlib.md5(document, usedforsecurity=False).hexdigest()
        (folder/(digest+'.pdf')).write_bytes(document)
        body = (forwards.image('1') + '<dataitem datatype="8"><datatitle>报告.pdf</datatitle>'
                f'<fullmd5>{digest}</fullmd5></dataitem>')
        self.add_forward('<dataitem datatype="17"><recorditem>' + escape(forwards.record(body))
                         + '</recorditem></dataitem>')
        for fmt in ('html', 'json', 'jsonl'):
            with self.subTest(format=fmt):
                job = self.export(format=fmt, includeAvatars=False)
                self.assertEqual(job['status'], 'completed', job['detail'])
                entry = self.service.task_file(job['id'])
                if fmt == 'html':
                    card = media.archive_rows(entry)[-1]['forward']
                    sidecar = json.loads((entry.parent/card['json']).read_text('utf8'))
                    rows = sidecar['messages'][0]['forward']['messages']
                    page = entry.parent/card['html']
                    nested = media.archive_rows(page)[0]['forward']
                    rendered = media.archive_rows(page.parent/nested['html'])
                    self.assertEqual([r['resources'] for r in rendered], [r['resources'] for r in rows])
                else:
                    rows = self.read(entry)[1][-1]['forward']['messages'][0]['forward']['messages']
                for row in rows:
                    self.assertNotIn('resource_status', row)
                    resource, = row['resources']
                    self.assertEqual(resource['status'], 'available')
                    self.assertTrue((entry.parent/resource['path']).is_file())
                self.assertEqual((entry.parent/rows[1]['resources'][0]['path']).read_bytes(), document)
                self.assertEqual(rows[1]['resources'][0]['name'], '报告.pdf')
                with Image.open(entry.parent/rows[0]['resources'][0]['path']) as exported:
                    self.assertEqual(exported.size, (12, 12))
                    self.assertEqual(exported.convert('RGB').getpixel((0, 0)), (0, 0, 255))

    def test_shared_index_resolves_documents_by_digest_and_keeps_names_scoped(self):
        folder = self.account/'msg/attach/original-chat'
        folder.mkdir(parents=True)
        digest = '2'*32
        hashed = folder/(digest+'.docx')
        hashed.write_bytes(b'synthetic document')
        (folder/'private.docx').write_bytes(b'unrelated file')
        shared = BatchMediaIndex(self.out)
        for session in (SESSION, 'another-chat'):
            with self.subTest(session=session), closing(Archive(self.library)) as archive, closing(
                    ResourceStore(archive.data, session, self.out, batch_media=shared)) as store:
                store._index_forward_media()
                self.assertEqual(store._candidates({'kind':'file', '_media':{'hashes':[digest]},
                                                    'extra':{'filename':'forwarded.docx'}}), [hashed])
                self.assertEqual(store._candidates({'kind':'file', 'extra':{'filename':'private.docx'}}), [])


if __name__ == '__main__':
    unittest.main()
