"""End-to-end tests on synthetic, already readable local media only."""
import base64
import hashlib
import io
import json
import os
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from core import incremental, media_preview
from core.account_exporting import MomentResources
from core.data import Archive
from core.incremental_media import read_chunk
from core.resources import ResourceStore, thumbnail_candidate
from tests import test_incremental as single, test_incremental_batch as batch
from tests.test_core import SESSION
from tests.test_resources import PNG
from wx4.reader import Wx4Data


def png(size):
    out = io.BytesIO()
    Image.new('RGB', (size, size), 'green').save(out, 'PNG')
    return out.getvalue()


def archive_rows(entry):
    return [row for chunk in single.manifest(entry)['chunks'] for row in read_chunk(entry, chunk)]


def reports(entry):
    for _, path in single.manifest(entry)['reports']:
        for line in (entry.parent/path).read_text('utf8').splitlines():
            yield json.loads(line)


class MediaUpdateTests(unittest.TestCase):
    run_job = single.IncrementalExportTests.run_job
    export = single.IncrementalExportTests.export
    start = single.IncrementalExportTests.start
    add = single.IncrementalExportTests.add
    preview = single.IncrementalExportTests.preview

    def setUp(self):
        single.IncrementalExportTests.setUp(self)
        self.account = Path(self.library['account_dir'])
        self.images = self.account/'msg/attach'/self.table[4:]/'2026-10/Img'
        self.digest = 'c'*32  # Fixture message 15 is missing this file.
        self.full = self.images/(self.digest+'_h.png')
        self.thumb = self.images/(self.digest+'_t.png')
        self.out = self.root/'out'
        self.out.mkdir()

    def test_full_image_upgrades_thumbnail_without_new_messages_or_rewriting_old_files(self):
        self.thumb.write_bytes(PNG)
        original = self.export(allowRemoteMedia=True)
        entry = self.service.task_file(original['id'])
        old = single.files(entry.parent)
        thumb_report = next(r for r in reports(entry) if r['message_id']=='15')
        self.assertTrue(thumb_report['thumbnail_only'])
        self.assertEqual((thumb_report['local_id'],thumb_report['shard'],thumb_report['create_time']), (15,0,1800000015))
        self.assertNotIn(str(self.account), json.dumps(thumb_report))
        self.assertEqual(self.preview(original)['choices'], [])
        self.full.write_bytes(png(48))
        preview = self.preview(original)
        self.assertEqual(single.files(entry.parent), old)
        self.assertEqual((preview['added'],preview['changed'],preview['repaired'],preview['remote']), (0,1,1,False))
        self.assertEqual([c['direction'] for c in preview['choices']], ['both'])
        updated = self.start(preview)
        self.assertEqual(updated['status'],'completed',updated['detail'])
        self.assertEqual((updated['progress'],updated['count'],updated['added'],updated['repaired']),
                         (100,original['count'],0,1))
        for path, data in old.items():
            if path != Path('index.html'):
                self.assertEqual((entry.parent/path).read_bytes(),data)
        rows = archive_rows(entry)
        self.assertEqual(len(rows),original['count'])
        item = next(r for r in rows if r['server_id']=='15')
        self.assertNotIn('resource_status',item)
        self.assertNotIn('resource_notice',item)
        self.assertEqual([r['role'] for r in item['resources']], ['main'])
        self.assertEqual((entry.parent/item['resources'][0]['path']).read_bytes(), png(48))
        self.assertTrue(list(reports(entry))[-1]['repaired'])
        self.assertEqual(updated['resource_summary'],self.export()['resource_summary'])
        with patch.object(ResourceStore, 'enrich', side_effect=AssertionError('do not revisit good media')):
            self.assertEqual(self.preview(updated)['choices'], [])

    def test_old_archive_with_no_gap_flags_upgrades_in_place(self):
        task = self.export()
        entry = self.service.task_file(task['id'])
        page = entry.read_bytes().partition(incremental.MARK)[0]
        view = single.manifest(entry)
        self.assertTrue(view['chunks'][0]['gaps'])
        page = page.replace(b', "gaps": true',b'')
        entry.write_bytes(page + incremental.MARK + hashlib.sha256(page).hexdigest().encode() + b' -->')
        self.assertNotIn('gaps',single.manifest(entry)['chunks'][0])
        (self.images/(self.digest+'_c.dat')).write_bytes(PNG)
        self.add(16, stamp=1800000016)
        result = self.start(self.preview(task))
        self.assertEqual(result['status'], 'completed',result['detail'])
        self.assertEqual((result['repaired'],result['added']), (1,1))
        self.assertEqual([r['server_id'] for r in archive_rows(entry)], ['1','2','10','11','12','13','14','15','16'])
        self.assertEqual(self.preview(result)['choices'],[])

    def test_stale_cancelled_and_damaged_repair_keep_old_archive(self):
        self.thumb.write_bytes(PNG)
        task = self.export()
        entry = self.service.task_file(task['id'])
        old = single.files(entry.parent)
        self.full.write_bytes(b'not an image')
        self.assertEqual(self.preview(task)['choices'],[])
        self.full.write_bytes(png(42))
        preview = self.preview(task)
        self.full.unlink()
        self.assertEqual(self.start(preview)['status'],'failed')
        self.assertEqual(single.files(entry.parent),old)
        self.full.write_bytes(png(42))
        self.assertEqual(self.start(self.preview(task),cancel=True)['status'],'cancelled')
        self.assertEqual(single.files(entry.parent),old)
        preview = self.preview(task)
        self.full.write_bytes(png(99))
        self.assertEqual(self.start(preview)['status'],'failed')
        self.assertEqual(single.files(entry.parent),old)
        preview = self.preview(task)
        with patch('core.incremental_media.write_payload', side_effect=OSError('disk full')):
            self.assertEqual(self.start(preview)['status'],'failed')
        self.assertEqual(single.files(entry.parent),old)
        self.assertEqual(self.start(self.preview(task))['status'],'completed')

    def test_repair_rejects_replaced_image_even_when_size_and_time_match(self):
        task = self.export()
        entry = self.service.task_file(task['id'])
        original = single.files(entry.parent)
        self.full.write_bytes(png(38).ljust(200,b'\0'))
        planned = self.preview(task)
        stat = self.full.stat()
        self.full.write_bytes(png(43).ljust(stat.st_size,b'\0'))
        os.utime(self.full,ns=(stat.st_atime_ns,stat.st_mtime_ns))
        self.assertEqual(self.full.stat().st_size,stat.st_size)
        self.assertEqual(self.start(planned)['status'],'failed')
        self.assertEqual(single.files(entry.parent),original)
        self.assertEqual(self.start(self.preview(task))['status'],'completed')

    def test_skip_is_respected_and_partial_exports_never_become_full_by_legacy_import(self):
        task = self.export(skipDownloadResourceTypes=['image'])
        self.full.write_bytes(PNG)
        self.assertFalse(self.preview(task)['choices'])
        self.service.library = dict(self.library, excluded_shards=[str(Path('message/message_1.db'))])
        partial = self.export()
        entry = self.service.task_file(partial['id'])
        self.service.library = self.library
        with self.assertRaisesRegex(ValueError,'不完整的快照'):
            self.service.preview_incremental(folder=entry.parent)

    def test_multiple_chunks_only_replace_the_affected_chunk_and_keep_original_order(self):
        with closing(sqlite3.connect(self.source)) as db, db:
            db.executemany(f'INSERT INTO "{self.table}" VALUES (?,?,1,?,2,?, ?,NULL,NULL)',
                           [(i,str(i),i,1800000000+i,'test '+str(i)) for i in range(16,570)])
        task = self.export()
        entry = self.service.task_file(task['id'])
        before = single.manifest(entry)
        self.assertEqual([c['gaps'] for c in before['chunks']], [True,False])
        self.full.write_bytes(png(11))
        self.add(571,stamp=1800000600)
        result = self.start(self.preview(task))
        self.assertEqual(result['status'],'completed',result['detail'])
        after = single.manifest(entry)
        self.assertEqual(before['chunks'][1],after['chunks'][1])
        self.assertNotEqual(before['chunks'][0]['file'],after['chunks'][0]['file'])
        self.assertEqual([r['local_id'] for r in archive_rows(entry)], [1,2,*range(10,570),571])
        self.assertEqual(result['resource_summary'],self.export()['resource_summary'])

    def test_recover_missing_document_and_video_without_fetching_anything(self):
        doc = self.account/'msg/file/fixture.pdf'
        video = self.account/'msg/video'/('b'*32+'.mp4')
        originals = {p:p.read_bytes() for p in (doc,video)}
        for p in originals:p.unlink()
        task = self.export()
        for p,v in originals.items():p.write_bytes(v)
        preview = self.preview(task)
        self.assertEqual(preview['repaired'],2)
        result = self.start(preview)
        self.assertEqual(result['status'],'completed',result['detail'])
        self.assertEqual(result['resource_summary'],self.export()['resource_summary'])
        self.assertEqual(self.preview(result)['choices'],[])

    def test_voice_aliases_and_chat_map_do_not_mix_other_sessions(self):
        import wave
        stream = io.BytesIO()
        with wave.open(stream,'wb') as audio:
            audio.setparams((1,2,16000,0,'NONE','uncompressed'))
            audio.writeframes(bytes(3200))
        sound = stream.getvalue()
        self.add(16,'<msg><voicemsg voicelength="100"/></msg>',34,stamp=1800000016)
        task = self.export()
        with closing(sqlite3.connect(self.source.parent/'media_0.db')) as db, db:
            db.execute('CREATE TABLE Name2Id_1(userName TEXT)')
            db.execute('INSERT INTO Name2Id_1 VALUES (?)',(SESSION,))
            db.execute('CREATE TABLE ChatName2Id(user_name TEXT)')
            db.executemany('INSERT INTO ChatName2Id VALUES (?)',[('other',),(SESSION,)])
            db.execute('CREATE TABLE voiceinfo(chatNameId INTEGER,svrId INTEGER,createTime INTEGER,voiceData BLOB)')
            db.executemany('INSERT INTO voiceinfo VALUES (?,?,?,?)',
                           [(1,16,2,b'other chat'),(2,16,1,sound),(1,17,1,b'foreign')])
        with closing(Archive(self.library)) as archive:
            self.assertEqual(list(archive.data.voice_blobs(SESSION,'16')), [sound])
            self.assertIsNone(archive.data.voice_blob(SESSION,'17'))
            self.assertIsNone(archive.data.voice_blob('unmapped','17'))
            self.assertIsNone(archive.data.voice_blob(SESSION,'1'*80))
        preview = self.preview(task)
        self.assertEqual((preview['added'],preview['repaired']), (0,1))
        entry = self.service.task_file(task['id'])
        before = single.files(entry.parent)
        def change_voice(blob):
            with closing(sqlite3.connect(self.source.parent/'media_0.db')) as db, db:
                db.execute('UPDATE voiceinfo SET voiceData=? WHERE chatNameId=2', (blob,))
        change_voice(sound[:-2]+b'aa')
        self.assertEqual(self.start(preview)['status'],'failed')
        self.assertEqual(single.files(entry.parent),before)
        change_voice(sound)
        result = self.start(self.preview(task))
        self.assertEqual(result['status'],'completed',result['detail'])
        entry = self.service.task_file(result['id'])
        resource, = archive_rows(entry)[-1]['resources']
        self.assertEqual(resource['kind'],'audio')
        with wave.open(str(entry.parent/resource['path'])) as audio:
            self.assertGreater(audio.getnframes(),0)
        self.assertEqual(result['resource_summary'],self.export()['resource_summary'])
        self.assertFalse(self.preview(result)['choices'])

    def test_preview_keeps_last_usable_thumbnail_until_full_image_arrives(self):
        self.thumb.write_bytes(PNG)
        with closing(Archive(self.library)) as archive:
            payload = dict(session=SESSION, shard=0, local_id=15, server_id='15')
            def image():
                result = media_preview.preview(archive,self.library,payload,self.out,lambda:None)
                return base64.b64decode(result['url'].split(',')[1])
            self.assertEqual(image(), PNG)
            with patch.object(ResourceStore, 'enrich', side_effect=AssertionError('cache not used')):
                self.assertEqual(image(), PNG)
            self.thumb.unlink()
            self.assertEqual(image(), PNG)
            self.full.write_bytes(png(36))
            self.assertEqual(image(), png(36))
            entry = next(self.out.rglob('preview.json'))
            cached = entry.parent/json.loads(entry.read_text('utf8'))['path']
            cached.write_bytes(b'truncated')
            self.assertEqual(image(), png(36))
            self.full.unlink()
            self.thumb.write_bytes(PNG)
            payload['retry'] = True
            self.assertEqual(image(), png(36))

    def test_preview_upgrades_compressed_copy_and_never_downgrades_a_good_original(self):
        cached = self.images/(self.digest+'_c.png')
        cached.write_bytes(png(8))
        with closing(Archive(self.library)) as archive:
            def image(retry=False):
                payload = dict(session=SESSION, shard=0, local_id=15, server_id='15', retry=retry)
                result = media_preview.preview(archive,self.library,payload,self.out,lambda:None)
                return base64.b64decode(result['url'].split(',')[1])
            self.assertEqual(image(),png(8))
            self.full.write_bytes(png(48))
            self.assertEqual(image(),png(48))
            self.full.unlink()
            self.assertEqual(image(retry=True),png(48))

    def test_legacy_preview_with_only_an_image_header_is_regenerated(self):
        self.full.write_bytes(png(30))
        with closing(Archive(self.library)) as archive:
            payload = dict(session=SESSION, shard=0, local_id=15, server_id='15')
            original = media_preview.preview(archive,self.library,payload,self.out,lambda:None)
            index = next(self.out.rglob('preview.json'))
            entry = json.loads(index.read_text('utf8'))
            entry.pop('stamp')
            index.write_text(json.dumps(entry),encoding='utf8')
            (index.parent/entry['path']).write_bytes(png(30)[:16])
            self.assertEqual(media_preview.preview(archive,self.library,payload,self.out,lambda:None),original)

    def test_candidate_priority_and_thumbnail_markers(self):
        other = self.images/'other'
        other.mkdir()
        smaller = self.images/(self.digest+'.png')
        larger = other/smaller.name
        smaller.write_bytes(png(2)+b' '*2048)
        larger.write_bytes(png(24))
        self.thumb.write_bytes(png(80))
        alternate = self.images/(self.digest+'_c.dat')
        alternate.write_bytes(PNG)
        with closing(Archive(self.library)) as archive, closing(ResourceStore(archive.data, SESSION, self.out)) as store:
            msg = next(r for r in archive.messages(SESSION) if r['local_id']==15)
            self.assertEqual(store._candidates(msg), [larger, smaller, alternate, self.thumb])
            self.assertTrue(thumbnail_candidate(alternate, {'thumbnail_hashes':[self.digest]}))

    def test_binary_hash_and_bad_metadata_are_scoped_to_the_right_message(self):
        ref = self.source.parent/'message_resource.db'
        with closing(sqlite3.connect(ref)) as db, db:
            db.execute('CREATE TABLE ChatName2Id_1(userName TEXT)')
            db.execute('INSERT INTO ChatName2Id_1 VALUES (?)',(SESSION,))
            db.execute('CREATE TABLE MessageResourceInfo (msg_svr_id,chat_id,md5 BLOB,local_id,create_time,local_type)')
            db.executemany('INSERT INTO MessageResourceInfo VALUES (?,?,?,?,?,?)',[
                ('15',1,bytes.fromhex('f'*32),15,'invalid',3),
                ('15',1,bytes.fromhex('9'*32),15,1800000015,43),
                ('15',2,bytes.fromhex('e'*32),15,1800000015,3),
                ('30',1,bytes.fromhex('a'*32),15,1800000015,3),
                (None,1,bytes.fromhex('b'*32),15,1800000016,3),
                ('15',1,bytes.fromhex('d'*32),15,1800000015,3)])
        target = self.images/('d'*32+'_c.dat')
        target.write_bytes(PNG)
        with closing(Archive(self.library)) as archive, closing(ResourceStore(archive.data, SESSION, self.out)) as store:
            msg = next(r for r in archive.messages(SESSION) if r['local_id']==15)
            self.assertEqual(store._candidates(msg),[target])
            self.assertNotIn('9'*32,store._source(msg))
            self.assertNotIn('d'*32,store._source(dict(msg,server_id='998')))
            self.assertNotIn('b'*32,store._source(dict(msg,server_id='')))

    def test_metadata_only_thumbnail_is_not_promoted_or_attached_to_another_time(self):
        ref = self.source.parent/'message_resource.db'
        with closing(sqlite3.connect(ref)) as db, db:
            db.execute('CREATE TABLE ResourceInfo(msg_svr_id,username,thumb_md5 BLOB,md5 BLOB,create_time)')
            db.executemany('INSERT INTO ResourceInfo VALUES (?,?,?,?,?)',[
                ('15',SESSION,bytes.fromhex('e'*32),None,1800000015000),
                ('15',SESSION,None,bytes.fromhex('d'*32),1800000012)])
        (self.images/('e'*32+'_c.png')).write_bytes(PNG)
        (self.images/('d'*32+'_h.png')).write_bytes(png(64))
        task = self.export()
        item=archive_rows(self.service.task_file(task['id']))[-1]
        self.assertEqual((item['resource_status'],item['resources'][0]['role']),('missing','thumbnail'))
        self.assertFalse(self.preview(task)['choices'])
        self.full.write_bytes(png(39))
        result = self.start(self.preview(task))
        self.assertEqual(result['status'],'completed',result['detail'])
        entry=self.service.task_file(result['id'])
        main, = archive_rows(entry)[-1]['resources']
        self.assertEqual((entry.parent/main['path']).read_bytes(),png(39))

    def test_bad_chunk_and_impossible_summary_are_rejected_without_changes(self):
        task = self.export()
        entry = self.service.task_file(task['id'])
        original = single.files(entry.parent)
        for bad in (None, [None], [{}], [{'status':'invalid','path':'x'}]):
            (self.out/'c000001.js').write_text('window.__wxChunk='+json.dumps([{'resources':bad}])+';', 'utf8')
            with self.assertRaisesRegex(ValueError,'分片'):
                read_chunk(self.out/'index.html',dict(file='c000001.js',count=1))
        for field in ('summary','flag','duplicate'):
            view=single.manifest(entry)
            if field=='summary':view['resource_summary']['missing']=-1
            if field=='flag':view['chunks'][0]['gaps']='false'
            if field=='duplicate':
                view['chunks']*=2
                view['count']*=2
            page=b'const manifest='+json.dumps(view).encode()
            raw=page+incremental.MARK+hashlib.sha256(page).hexdigest().encode()+b' -->'
            with self.assertRaisesRegex(ValueError,'归档文件'):
                incremental.read_index(raw)
        self.assertEqual(single.files(entry.parent),original)

    def test_moment_candidates_prioritize_full_images_over_compressed_siblings(self):
        folder = self.account/'cache/2026-10/Sns'
        folder.mkdir(parents=True)
        for suffix,size in (('_t',96),('_c',80),('',60),('_h',45)):
            (folder/(self.digest+suffix+'.png')).write_bytes(png(size))
        with closing(Archive(self.library)) as archive, closing(ResourceStore(archive.data,'',self.out)) as store:
            hints=dict(hashes=[self.digest],main_hashes=[self.digest])
            candidates=MomentResources(store).local_candidates(hints)
            self.assertEqual([(p.stem[32:],role) for p,role in candidates],
                             [('_h','main'),('','main'),('_c','main'),('_t','thumbnail')])

    def test_plain_filenames_never_pick_backups_or_files_of_another_session(self):
        from core.resources import BatchMediaIndex
        original=self.account/'msg/file/fixture.pdf'
        backup=original.with_suffix('.pdf.bak')
        original.rename(backup)
        other=self.account/'msg/attach'/('d'*32)/original.name
        other.parent.mkdir()
        other.write_bytes(b'not this session')
        msg={'kind':'file','extra':{'filename':original.name}}
        for shared in (None, BatchMediaIndex(self.out)):
            with closing(Archive(self.library)) as archive, closing(ResourceStore(
                    archive.data, SESSION, self.out,batch_media=shared)) as store:
                self.assertEqual(store._candidates(msg),[])
                store._index_forward_media()
                self.assertEqual(store._candidates(msg),[])
        original.write_bytes(b'%PDF-1.4')
        with closing(Archive(self.library)) as archive, closing(ResourceStore(archive.data, SESSION, self.out)) as store:
            self.assertEqual(store._candidates(msg),[original])

    def test_document_with_thumbnail_metadata_exports_the_real_document(self):
        self.thumb.with_suffix('.dat').write_bytes(PNG)
        body=f'<msg><appmsg><type>6</type><title>fixture.pdf</title><thumbfullmd5>{self.digest}</thumbfullmd5></appmsg></msg>'
        self.add(16,body,49,stamp=1800000016)
        entry=self.service.task_file(self.export()['id'])
        doc,=archive_rows(entry)[-1]['resources']
        self.assertEqual((entry.parent/doc['path']).read_bytes(), (self.account/'msg/file/fixture.pdf').read_bytes())

    def test_document_paths_ignore_only_digest_thumbnail_files(self):
        self.thumb.with_suffix('.dat').write_bytes(PNG)
        actual = self.account/'msg/file/paper_t.pdf'
        actual.write_bytes(b'document')
        with closing(Archive(self.library)) as archive, closing(ResourceStore(archive.data, SESSION, self.out)) as store:
            msg = {'kind':'file','extra':{'filename':actual.name},
                   '_media':{'paths':[self.thumb.with_suffix('.dat').name,actual.name]}}
            self.assertEqual(store._candidates(msg),[actual])

    def test_voice_missing_chat_column_uses_unique_audio_only(self):
        with closing(sqlite3.connect(self.source.parent/'media_0.db')) as db,db:
            db.execute('CREATE TABLE Name2Id(userName TEXT)')
            db.execute('INSERT INTO Name2Id VALUES(?)',(SESSION,))
            db.execute('CREATE TABLE VoiceInfo(svrId INTEGER,createTime INTEGER,voiceData BLOB)')
            db.executemany('INSERT INTO VoiceInfo VALUES(?,?,?)',
                           [(17,1,b'one'),(17,2,b'one'),(18,1,b'left'),(18,2,b'right'),(-1,1,b'negative')])
        with closing(Archive(self.library)) as archive:
            self.assertEqual(archive.data.voice_blob(SESSION,17), b'one')
            self.assertIsNone(archive.data.voice_blob(SESSION,18))
            self.assertIsNone(archive.data.voice_blob(SESSION,-1))

    def test_unassigned_voice_is_rejected_when_the_same_id_belongs_to_another_chat(self):
        with closing(sqlite3.connect(self.source.parent/'media_0.db')) as db,db:
            db.execute('CREATE TABLE ChatName2Id(userName TEXT)')
            db.executemany('INSERT INTO ChatName2Id VALUES(?)',[(SESSION,),('foreign',)])
            db.execute('CREATE TABLE VoiceInfo(chat_name_id,svr_id,voice_data)')
            db.executemany('INSERT INTO VoiceInfo VALUES(?,?,?)',
                           [(None,17,b'safe'),(None,18,b'orphan'),(2,18,b'foreign')])
        with closing(Archive(self.library)) as archive:
            self.assertEqual(archive.data.voice_blob(SESSION,17),b'safe')
            self.assertIsNone(archive.data.voice_blob(SESSION,18))
            self.assertEqual(archive.data.voice_blob('foreign',18),b'foreign')

    def test_duplicate_generic_filenames_do_not_guess(self):
        directory = self.account/'msg/file/other'
        directory.mkdir()
        (directory/'fixture.pdf').write_bytes(b'another document')
        task = self.export()
        row = next(r for r in reports(self.service.task_file(task['id'])) if r['message_id']=='14')
        self.assertEqual((row['status'],row['reason']), ('missing','ambiguous_filename'))
        self.assertEqual(row['resources'],[])

    def test_destination_failure_is_not_reported_as_a_missing_moment_or_favorite(self):
        from core.favorites import FavoriteResources
        from core.resources import AttachmentWriteError
        self.full.write_bytes(PNG)
        def fail(*args, **kwargs):
            raise PermissionError('synthetic write error')
        with closing(Archive(self.library)) as archive, closing(ResourceStore(archive.data,'',self.out,write=fail)) as store:
            with self.assertRaisesRegex(AttachmentWriteError,'写入失败'):
                MomentResources(store).convert(self.full, 'image', {})
            resolver = FavoriteResources(store, self.library)
            resolver.index()
            digest = hashlib.md5(PNG,usedforsecurity=False).hexdigest()
            store.index.execute('INSERT INTO favorite_files VALUES (?, ?, ?, ?)',(digest,str(self.full),'main',0))
            block = dict(kind='image',resources=[],_media={'fullmd5':digest,'thumbfullmd5':''})
            with self.assertRaisesRegex(AttachmentWriteError,'写入失败'):
                resolver.resolve(block)
            self.assertFalse(any(store.stats.values()))

    def test_moment_export_prefers_new_local_file_to_cached_thumbnail(self):
        cache = self.root/'prior'
        cache.mkdir()
        (cache/'old.png').write_bytes(PNG)
        folder = self.account/'cache/2026-10/Sns'
        folder.mkdir(parents=True)
        full = folder/(self.digest+'_c.png')
        full.write_bytes(png(47))
        item = {'kind':'image','_media':{'hashes':[self.digest],'main_hashes':[self.digest]}}
        with closing(Archive(self.library)) as archive, closing(ResourceStore(archive.data,'',self.out)) as store:
            resolver = MomentResources(store)
            resolver.cache = cache
            resolver.cached = {resolver.media_key(item):{'kind':'image','status':'thumbnail','resources':[
                {'kind':'image','role':'thumbnail','path':'old.png'}]}}
            result = resolver.resolve(item,True,False)
            self.assertEqual(result['status'],'available')
            self.assertEqual((self.out/result['resources'][0]['path']).read_bytes(),png(47))
            full.unlink()
            self.assertEqual(resolver.resolve(item,True,False)['status'],'thumbnail')
            self.assertNotEqual(resolver.resolve(item,True,False,allow_thumbnail=False)['status'],'thumbnail')


class BatchRepairTests(unittest.TestCase):
    setUp = batch.IncrementalBatchTests.setUp
    run_job = batch.IncrementalBatchTests.run_job
    export = batch.IncrementalBatchTests.export
    preview = batch.IncrementalBatchTests.preview

    def test_repair_preserves_closed_interval_with_filtered_system_rows_at_both_ends(self):
        table=Wx4Data.msg_table_for('unchanged')
        with closing(sqlite3.connect(self.root/'db/message/message_0.db')) as db,db:
            db.execute(f'UPDATE "{table}" SET local_type=3,message_content=? WHERE local_id=31',
                       ('<msg><img md5="'+'e'*32+'"/></msg>',))
            db.executemany(f'INSERT INTO "{table}" VALUES(?,?,10000,1,2,?,?,NULL,NULL)',
                           [(30,'30',batch.BASE-1,'start'),(33,'33',batch.BASE+61,'end')])
        task=self.export(sessions=['unchanged'],start=batch.MINUTE,end=batch.MINUTE,includeSystemMessages=False)
        entry=self.service.task_file(task['id'])
        old=single.manifest(entry)
        photo=self.root/'msg/attach'/table[4:]/('e'*32+'_h.png')
        photo.parent.mkdir(parents=True)
        photo.write_bytes(PNG)
        preview=self.preview(task)
        self.assertEqual((preview['added'],preview['repaired']),(0,1))
        result=self.run_job('start_incremental',dict(token=preview['token']))
        self.assertEqual(result['status'],'completed',result['detail'])
        view=single.manifest(entry)
        self.assertEqual(view['filters'],old['filters'])
        self.assertEqual(view['incremental']['source'],old['incremental']['source'])
        self.assertFalse(self.preview(result)['choices'])

    def test_two_sides_and_two_repairs_do_not_modify_unchanged_child(self):
        library = self.service.library
        db_path = Path(library['root'])/'message/message_0.db'
        images = []
        with closing(sqlite3.connect(db_path)) as db, db:
            for session,mid,h in ((SESSION,13,'e'*32),('friend',21,'f'*32)):
                table = Wx4Data.msg_table_for(session)
                db.execute(f'UPDATE "{table}" SET local_type=3,message_content=? WHERE local_id=?',
                           (f'<msg><img md5="{h}"/></msg>',mid))
                images.append(self.root/'msg/attach'/table[4:]/(h+'_c.png'))
        task = self.export(sessions=list(batch.ROWS),start=batch.MINUTE,end=batch.MINUTE)
        entry = self.service.task_file(task['id'])
        views = {single.manifest(p)['session']:p for p in entry.parent.glob('*/index.html')}
        unchanged = single.files(views['unchanged'].parent)
        for image in images:
            image.parent.mkdir(parents=True)
            image.write_bytes(PNG)
        preview = self.preview(task)
        self.assertEqual(preview['repaired'],2)
        self.assertEqual((preview['before'],preview['after']),(2,3))
        self.assertEqual({c['repaired'] for c in preview['choices']},{2})
        result = self.run_job('start_incremental',dict(token=preview['token'],direction='before'))
        self.assertEqual(result['status'],'completed',result['detail'])
        self.assertEqual((result['added'],result['repaired']), (2,2))
        self.assertEqual(single.files(views['unchanged'].parent),unchanged)
        for session in (SESSION,'friend'):
            view = single.manifest(views[session])
            self.assertEqual(view['resource_summary']['missing'],0)
            self.assertEqual(view['resource_summary']['available'],1)
        rest = self.preview(result)
        self.assertEqual((rest['added'],rest['repaired']),(3,0))
