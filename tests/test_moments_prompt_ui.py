"""Only a synthetic clipboard and tutorial fixture. No account, script or OS input."""
import unittest

from playwright.sync_api import expect

from core.themes import palette
from tests import test_startup_tutorial_ui as harness


class MomentsPromptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness.StartupTutorialUiTests.setUpClass()

    @classmethod
    def tearDownClass(cls):
        harness.StartupTutorialUiTests.tearDownClass()

    def open_tutorial(self):
        case = harness.StartupTutorialUiTests()
        self.addCleanup(case.doCleanups)
        page = case.page(seen=True, assets_seen=False)
        page.set_viewport_size({'width':1062, 'height':720})
        page.evaluate("""()=>{
          window.__copied=[]
          Object.defineProperty(navigator,'clipboard',{configurable:true,
            value:{writeText:async text=>window.__copied.push(text)}})
          window.__wce.setTab('moments')
        }""")
        dialog = page.get_by_role('dialog', name='朋友圈怎么导出？', exact=True)
        expect(dialog).to_be_visible()
        return page, dialog

    def test_copy_keeps_tutorial_open_and_other_guides_unchanged(self):
        page, dialog = self.open_tutorial()
        first = dialog.locator('.tutorial-step').first
        for text in ('慢慢翻', '等图片加载', '可能缓存高清图', '不一定要逐张点开', '缩略图'):
            expect(first).to_contain_text(text)
        guide = dialog.locator('.tutorial-button-guide')
        expect(guide).to_contain_text('自动翻页可能触发微信限制')
        button = guide.get_by_role('button', name='复制 AI 提示词', exact=True)
        self.assertGreater(button.bounding_box()['x'], guide.get_by_role('heading',name='刷新资源快照').bounding_box()['x'])
        self.assertEqual(page.evaluate('window.__copied'), [])
        button.click()
        expect(guide.get_by_role('button', name='已复制提示词', exact=True)).to_be_visible()
        prompt, = page.evaluate('window.__copied')
        self.assertEqual([line[:2] for line in prompt.splitlines() if line[:1].isdigit()], ['1.','2.','3.','4.','5.'])
        for text in ('Windows','已获本人同意','不要读取微信内存或密钥','出现验证或限制提示','不要重试','先只翻两到三个月'):
            self.assertIn(text,prompt)
        dialog.get_by_role('button',name='关闭教程',exact=True).click()
        for kind in ('stickers','favorites'):
            page.evaluate('(kind)=>window.__wce.setTab(kind)',kind)
            guide = page.locator('.asset-tutorial')
            expect(guide).to_be_visible()
            expect(guide).not_to_contain_text('AI 提示词')
            guide.get_by_role('button',name='关闭教程',exact=True).click()
            expect(guide).to_have_count(0)

    def test_dark_small_window_has_selectable_fallback_without_clipboard_access(self):
        page, dialog = self.open_tutorial()
        page.set_viewport_size({'width':480,'height':600})
        page.evaluate("""colors=>{
          document.documentElement.classList.add('dark')
          for(const [name,value] of Object.entries(colors))document.documentElement.style.setProperty('--'+name,value)
          Object.defineProperty(navigator,'clipboard',{value:undefined})
        }""",palette('dark','violet'))
        dialog.get_by_role('button',name='复制 AI 提示词',exact=True).click()
        field = dialog.get_by_role('textbox',name='朋友圈 AI 提示词',exact=True)
        expect(field).to_be_visible()
        self.assertIn('刷新快照、预览抽查',field.input_value())
        self.assertFalse(dialog.locator('.tutorial-main').evaluate('el=>el.scrollWidth>el.clientWidth'))
        self.assertEqual(page.evaluate('window.__copied'), [])
