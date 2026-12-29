"""Ordinary photos only. No snapshot, account or network required."""
import base64
import io
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from core.account_exporting import MomentResources, local_moments_previews
from core.media_preview import _cached, image_response
from core.resources import ResourceStore


def picture(fmt, size=(30, 12)):
    output = io.BytesIO()
    if fmt == 'JPEG':
        exif = Image.Exif()
        exif[274] = 6
        Image.new('RGB', size, 'red').save(output, fmt, exif=exif)
    else:
        Image.new('RGBA', size, (0, 0, 0, 0)).save(output, fmt)
    return output.getvalue()


def decoded(url):
    return Image.open(io.BytesIO(base64.b64decode(url.split(',')[1])))


class PlainPhotoTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.root / 'preview'
        self.cache.mkdir()
        self.enterContext(patch('core.resources.ImageKeys', create=True))
        self.data = SimpleNamespace(root=self.root, cache_root=self.root / 'cache', name_of=str, wxid='test')
        self.item = {'kind': 'image', '_media': {}}

    def test_resized_photos_keep_orientation_and_alpha(self):
        with decoded(image_response(picture('JPEG'), 15)['url']) as jpeg:
            self.assertEqual(jpeg.size, (6, 15))
            self.assertNotIn(274, jpeg.getexif())
        with decoded(image_response(picture('PNG'), 15)['url']) as png:
            self.assertEqual(png.size, (15, 6))
            self.assertEqual(png.mode, 'RGBA')
            self.assertEqual(png.getpixel((0, 0))[-1], 0)

    def test_intact_small_photos_are_passed_through_but_truncated_ones_fail_cleanly(self):
        for fmt in ('JPEG', 'PNG'):
            raw = picture(fmt)
            self.assertEqual(base64.b64decode(image_response(raw)['url'].split(',')[1]), raw)
            for data in (raw[:18], raw[:-8]):
                with self.subTest(fmt=fmt, length=len(data)):
                    result = image_response(data)
                    self.assertNotIn('url', result)
                    self.assertTrue(result.get('notice'))

    def test_png_with_damaged_checksum_is_not_served_as_a_good_image(self):
        png = bytearray(picture('PNG'))
        png[-13] ^= 1  # Last byte of the IDAT checksum, with all pixels intact.
        self.assertNotIn('url', image_response(bytes(png)))

    def test_only_relative_files_inside_the_preview_folder_are_accepted(self):
        path = self.cache / '图 # 50%.jpg'
        path.write_bytes(picture('JPEG'))
        meta = self.cache / 'preview.json'
        for name in (path.name, str(path), '../preview/' + path.name, None, 'bad\0path'):
            with self.subTest(name=name):
                meta.write_text(json.dumps({'kind': 'image', 'path': name}), encoding='utf-8')
                self.assertEqual(bool(_cached(meta)), name == path.name)

    def prepare(self, name, blob):
        (self.cache / name).write_bytes(blob)
        records = {MomentResources.media_key(self.item): {
            'kind': 'image', 'status': 'available', 'resources': [{'kind': 'image', 'path': name}]}}
        (self.cache / 'media.json').write_text(json.dumps(records), encoding='utf-8')

    def test_moment_export_uses_real_format_and_preserves_original_bytes(self):
        out = self.root / '导出 # 50%'
        out.mkdir()
        with closing(ResourceStore(self.data, '', out, remote_media=False)) as store:
            for name, fmt, ext in [('图片 # 1.JPG', 'PNG', '.png'), ('无扩展名', 'JPEG', '.jpg')]:
                with self.subTest(name=name):
                    original = picture(fmt)
                    self.prepare(name, original)
                    result = MomentResources(store, self.cache).resolve(self.item, True, False)
                    resource, = result['resources']
                    path = out / resource['path']
                    self.assertEqual(path.suffix, ext)
                    self.assertEqual(path.read_bytes(), original)
                    self.assertEqual((self.cache / name).read_bytes(), original)

    def test_bad_favorite_picture_does_not_block_the_next_one(self):
        from unittest.mock import MagicMock
        from core.service import Service

        service = MagicMock(library={'root': str(self.root)}, _closed=False)
        service.read_archive.return_value.__enter__.return_value.data = self.data
        blocks = [{'kind': 'image', 'resources': []} for _ in range(3)]
        items = (row for row in [{'blocks': blocks}])

        def resolve(resolver, block):
            if block is blocks[0]:
                return
            blob = b'bad' if block is blocks[1] else picture('JPEG')
            block['resources'].append(resolver.store._copy(str(len(blob)), 'image', blob, '.jpg'))

        with patch('core.favorites.FavoriteCatalog.items', return_value=items), \
             patch('core.favorites.FavoriteResources.resolve', new=resolve):
            result = Service.favorite_preview(service, {'id': '1'})
        self.assertTrue(result['preview_notice'])
        self.assertNotIn('url', result['blocks'][1]['resources'][0])
        with decoded(result['blocks'][2]['resources'][0]['url']) as image:
            self.assertEqual(image.size, (12, 30))
        self.assertNotIn('"path"', json.dumps(result))

    def test_moment_cache_with_jpeg_markers_but_no_pixels_is_recreated(self):
        self.prepare('透明.png', picture('PNG'))
        post = {'_key': 'a', '_row_id': '1', 'author': 'test', 'media': [self.item]}

        def render():
            row, = local_moments_previews(SimpleNamespace(data=self.data), {'root': str(self.root)}, [post])
            return row['thumbnails'][0]

        first = render()
        path, = (self.data.cache_root / 'previews').glob('moments-*.jpg')
        path.write_bytes(path.read_bytes()[:16] + b'\xff\xd9')
        self.assertEqual(render(), first)
        with patch.object(MomentResources, 'resolve', side_effect=AssertionError('cache miss')):
            self.assertEqual(render(), first)
        with decoded(first) as photo:
            self.assertGreater(min(photo.getpixel((0, 0))), 240)
