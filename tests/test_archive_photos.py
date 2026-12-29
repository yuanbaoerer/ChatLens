"""Offline archive viewer checks using only a temporary folder of ordinary photos."""
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, 'Playwright is required for archive viewer tests')
class ArchivePhotoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        if sys.platform != 'win32' and not Path(driver.chromium.executable_path).exists():
            raise unittest.SkipTest('Playwright Chromium is not installed')
        cls.browser = driver.chromium.launch(channel='msedge' if sys.platform == 'win32' else None)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        Image.new('RGB', (64, 24), 'blue').save(folder / '原图 #1 50%.jpg')
        Image.new('RGBA', (32, 48), 'red').save(folder / '图%20片.png')
        (folder / 'broken.png').write_bytes(b'not a PNG')
        script = (Path(__file__).resolve().parents[1] / 'ui' / 'archive-media.js').read_text('utf-8')
        html = folder / 'index.html'
        html.write_text('<main></main><script>' + script + """
            const root = document.querySelector('main');
            MoectMedia.mount(root);
            function photo(name, linkClass, imageClass, parent = root) {
              const a = document.createElement('a'), img = document.createElement('img');
              a.className = linkClass;
              img.className = imageClass;
              img.loading = 'lazy';
              a.href = img.src = MoectMedia.localPath(name);
              a.append(img);
              parent.append(a);
              return img;
            }
            photo('原图 #1 50%.jpg', 'photo-link', 'photo');
            photo('图%20片.png', '', 'attachment');
        </script>""", encoding='utf-8')
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.page.goto(html.as_uri())

    def test_invalid_paths_do_not_abort_rendering(self):
        self.assertEqual(self.page.evaluate("""() => [
            '../outside.png', '/absolute.jpg', 'C:/local.png',
            'photos/' + String.fromCharCode(0xd800) + '.jpg', '照片 #1.png'
        ].map(MoectMedia.localPath)"""), ['', '', '', '', '%E7%85%A7%E7%89%87%20%231.png'])

    def test_failed_photos_keep_links_and_do_not_break_chat_or_gallery(self):
        self.page.evaluate("""() => {
            photo('broken.png', 'photo-link', '');
            photo('missing.jpg', '', 'comment-media');
            const chat = photo('chat.jpg', '', 'attachment');
            chat.onerror = () => root.append('聊天图片错误提示');
        }""")
        items = self.page.locator('main')
        expect(items).to_contain_text('聊天图片错误提示')
        for name in ('broken.png', 'missing.jpg'):
            expect(items.locator(f'a[href="{name}"]')).to_contain_text('图片无法加载')
        items.locator('.photo').click()
        dialog = self.page.get_by_role('dialog')
        expect(dialog.locator('.moect-image-toolbar span')).to_have_text('1 / 2')
        expect(dialog.locator('img')).to_have_css('width', '64px')
        dialog.get_by_role('button', name='下一张').click()
        expect(dialog.locator('img')).to_have_css('width', '32px')

    def test_collapsed_comments_are_not_in_gallery(self):
        self.page.evaluate("""() => {
            photo('原图 #1 50%.jpg', '', 'attachment').hidden = true;
            const details = document.createElement('details');
            details.innerHTML = '<summary>评论</summary>';
            root.append(details);
            photo('图%20片.png', '', 'comment-media', details);
            const offscreen = photo('图%20片.png', 'photo-link', 'photo');
            offscreen.style.cssText = 'position:absolute;top:15000px';
        }""")
        for count in (3, 4, 3):
            self.page.locator('main .photo').first.click()
            dialog = self.page.get_by_role('dialog')
            expect(dialog.locator('.moect-image-toolbar span')).to_have_text(f'1 / {count}')
            dialog.get_by_role('button', name='关闭图片预览').click()
            self.page.locator('summary').click()
