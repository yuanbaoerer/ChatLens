"""Issue 6–8 regressions; synthetic files and mocked process access only."""
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.account_exporting import export_moments
from core.exporting import export_session
from core.image_recovery import recent_image_samples
from core.resources import ResourceStore
from core.service import Service
from core.sticker_cache import StickerCache
from tests.test_account_assets import asset_fixture, FAVORITE
from tests.test_core import SESSION
from tests.test_image_recovery import encrypted_image
from tests.test_resources import PNG, ASSETS


class IssueMediaRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.library, self.emoticon_key = asset_fixture(self.root)
        self.service = Service(ASSETS, self.root / 'state')
        self.service.library = self.service.config['library'] = self.library
        self.addCleanup(self.service.shutdown)
        self.key = b'SyntheticKey1234'
        self.sns = Path(self.library['account_dir']) / 'cache/2026-11/Sns/Img' / FAVORITE[:2] / FAVORITE
        self.sns.write_bytes(encrypted_image(self.key))
        for target in ('core.media_codec.find_dat_aes_key', 'core.sticker_cache.discover_emoticon_key'):
            context = patch(target, return_value=None)
            context.start();self.addCleanup(context.stop)
        context = patch('core.media_codec.app_data_root', return_value=self.root / 'state')
        context.start();self.addCleanup(context.stop)

    def test_preview_is_local_and_encrypted_is_not_reported_as_missing(self):
        with patch('core.resources.ResourceStore._download', side_effect=AssertionError('Preview must stay offline')):
            preview = self.service.account_assets({'kind': 'moments'})
        post = next(post for post in preview['posts'] if post['id'] == '100')
        self.assertFalse(post['thumbnails'])
        self.assertIn('encrypted', post['media_status'])
        output = self.root / 'output';output.mkdir()
        with self.service.read_archive() as archive:
            export_moments(archive, self.library, {}, output, ASSETS, lambda *args: None, lambda: None, lambda _: None)
        result = json.loads((output / 'data.json').read_text(encoding='utf-8'))
        post = next(post for post in result['items'] if post['id'] == '100')
        self.assertEqual(post['media_diagnostics'][0]['reason'], 'aes_key_unavailable')
        self.assertGreater(result['resource_summary']['encrypted'], 0)
        self.assertNotIn(self.key.decode(), (output / 'resource-report.jsonl').read_text(encoding='utf-8'))

    def test_recent_samples_are_sorted_and_do_not_include_other_accounts(self):
        recent = self.sns.with_name('f' * 32)
        recent.write_bytes(encrypted_image(self.key));os.utime(recent, (200, 200));os.utime(self.sns, (100, 100))
        (self.root / 'other-account.dat').write_bytes(encrypted_image(self.key))
        with self.service.read_archive() as archive:
            samples = recent_image_samples(archive.data)
        self.assertEqual(samples, [recent, self.sns])

    def test_manual_chat_retry_searches_account_cache_without_network(self):
        original = Path(self.library['account_dir']) / 'msg/attach' / hashlib.md5(SESSION.encode()).hexdigest() / ('2026-10/Img/' + 'a' * 32 + '.dat')
        moved = Path(self.library['account_dir']) / 'cache/2026-11/Chat/' / original.name
        moved.parent.mkdir(parents=True);original.replace(moved)
        hint = {'session': SESSION, 'shard': 0, 'local_id': 10, 'server_id': '10'}
        with patch('core.resources.ResourceStore._download', side_effect=AssertionError('Preview must stay offline')):
            self.assertNotIn('url', self.service.preview_media(hint))
            result = self.service.preview_media({**hint, 'retry': True})
        self.assertTrue(result['url'].startswith('data:image/png;base64,'))

    def test_chat_emoji_reuses_the_same_local_cache_as_sticker_export(self):
        output = self.root / 'emoji';output.mkdir()
        message = {'kind':'emoji', 'sender_wxid':'', 'text':'[动画表情]', 'create_time':1800000000,
                   '_media':{'hashes':[FAVORITE]}, 'extra':{}}
        with self.service.read_archive() as archive:
            with patch.object(archive, 'messages', return_value=iter([message])), \
                 patch('core.sticker_cache.discover_emoticon_key', return_value=self.emoticon_key) as recover:
                result = export_session(archive, {'username':SESSION, 'display':'合成会话'}, {'format':'json'},
                                        output, ASSETS, lambda _: None, lambda: None)
                recover.assert_called_once()
            exported = json.loads(Path(result['path']).read_text(encoding='utf-8'))['messages'][0]
            self.assertEqual((output/exported['resources'][0]['path']).read_bytes(), PNG)
            store = ResourceStore(archive.data, SESSION, output, preview=True)
            try:
                with patch.object(store, '_download', side_effect=AssertionError('Local cache must not download')):
                    previewed = store.enrich(message)
                self.assertEqual(previewed['resources'][0]['kind'], 'image')
                self.assertEqual((output / previewed['resources'][0]['path']).read_bytes(), PNG)
                self.assertEqual(store.sticker_decoder.scan_timeout, 0)
            finally:
                store.close()

    def test_unverified_emoticon_key_is_not_persisted(self):
        output = self.root / 'invalid-emoji';output.mkdir()
        with self.service.read_archive() as archive:
            store = ResourceStore(archive.data, SESSION, output)
            try:
                decoder = StickerCache(archive.data, store.codec, lambda: None)
                raw = decoder.safe_read(decoder.base / 'Persist' / FAVORITE[:2] / FAVORITE)
                with patch('core.sticker_cache.discover_emoticon_key', return_value=b'WrongSynthetic01'):
                    self.assertIsNone(decoder.render(raw))
                self.assertIsNone(decoder.key)
                self.assertFalse(decoder.key_path.exists())
            finally:
                store.close()


if __name__ == '__main__':
    unittest.main()
