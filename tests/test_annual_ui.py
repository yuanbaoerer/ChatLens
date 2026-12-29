"""Exercise the built-in report and the real settings bridge using offline demo data."""
from pathlib import Path
import tempfile
import unittest
from PIL import Image
from playwright.sync_api import expect
from core.service import Service
from tests import test_release125_ui as harness

ROOT=Path(__file__).resolve().parents[1]

class AnnualUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness.Release125UiTests.setUpClass()

    @classmethod
    def tearDownClass(cls):
        harness.Release125UiTests.tearDownClass()

    def setUp(self):
        self.dir=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.svc=svc=Service(ROOT/'ui',self.dir/'app')
        self.addCleanup(svc.shutdown)
        svc.demo()
        svc.config['export_dir']=str(self.dir/'out')
        host=harness.Release125UiTests()
        self.addCleanup(host.doCleanups)
        self.preview_requests=[]
        self.page,self.errors=host.app(viewport={'width':1062,'height':800})
        def invoke(action,payload):
            try:
                if action=='qce_preview':
                    self.preview_requests.append(payload)
                if action=='state':
                    data=svc.state()
                    return {'result':{k:data[k] for k in ('plugins','session_scope','annual_enabled','tasks')}}
                return {'result':svc.call(action,payload)}
            except Exception as error:
                return {'error':str(error)}
        self.page.expose_function('invokeAnnual',invoke)
        self.page.add_init_script("""document.addEventListener('readystatechange',()=>{
          const old=window.pywebview.api.invoke
          window.pywebview.api.invoke=async(action,payload={})=>{
            if(action==='state'){
              const s=await old('state')
              Object.assign(s.result,(await window.invokeAnnual('state',{})).result)
              return s
            }
            if(action.startsWith('annual_')||action.startsWith('plugin_')||action==='sessions'||action==='qce_preview'||(action==='settings'&&'annual_enabled' in payload))return window.invokeAnnual(action,payload)
            return old(action,payload)
          }
        },{once:true})""")
        self.page.emulate_media(reduced_motion='no-preference')
        self.page.reload()

    def verify_reveal(self, file):
        p=self.page
        toast=p.locator('[data-qce-toaster] .toast-glass').filter(has_text=file.name)
        expect(toast).to_have_count(1)
        toast.get_by_role('button',name='打开文件位置',exact=True).click()
        task=self.svc.state()['tasks'][0]
        p.wait_for_function("id=>window.__exportActions.some(a=>a.action==='open_task_folder'&&a.payload.id===id)",arg=task['id'])
        self.assertEqual(self.svc.task_file(task['id']),file.resolve())

    def verify_export(self, mode, total):
        self.page.get_by_role('button',name='导出 HTML',exact=True).click()
        name='2026年双人年报 - 林间.html' if mode=='双人' else '2026年个人年报.html'
        expect(self.page.get_by_text(name,exact=True)).to_be_visible()
        file=self.dir/'out'/name
        self.assertTrue(file.is_file())
        self.verify_reveal(file)
        context=self.page.context.browser.new_context(offline=True,viewport={'width':390,'height':760})
        try:
            tab=context.new_page()
            errors=[]
            tab.on('pageerror',lambda e:errors.append(str(e)))
            tab.on('request',lambda r:errors.append(r.url) if r.url.startswith(('http:','https:')) else None)
            tab.emulate_media(color_scheme='light' if self.svc.config['theme']=='dark' else 'dark')
            tab.goto(file.as_uri())
            colors=tab.evaluate('''()=>{const s=getComputedStyle(document.documentElement);
                return [s.colorScheme,s.getPropertyValue('--primary').trim(),s.getPropertyValue('--card').trim()]}''')
            appearance=self.svc.appearance()
            self.assertEqual(colors,[self.svc.config['theme'],appearance['primary'],appearance['card']])
            with tab.expect_download() as download:
                tab.get_by_role('button',name='保存海报',exact=True).click()
            self.assertEqual(download.value.suggested_filename,file.stem+'.png')
            expect(tab.locator('article .big')).to_have_text(total)
            expect(tab.get_by_role('button',name='导出 HTML')).to_have_count(0)
            chapters=tab.get_by_role('navigation').get_by_role('button')
            self.assertEqual(chapters.count(),9 if mode=='个人' else 7)
            for chapter in chapters.all():
                title=chapter.inner_text()
                chapter.click()
                expect(tab.get_by_role('article',name=title)).to_be_visible()
                expect(tab.locator('[data-do="export"],[data-do="preview"],[data-do^="dual:"],[data-do="dayPreview"]')).to_have_count(0)
                self.assertTrue(tab.locator('article').evaluate('el=>el.scrollWidth<=el.clientWidth+1'),title)
            tab.get_by_role('button',name='再看一遍').click()
            expect(tab.locator('article .big')).to_have_text(total)
            self.assertFalse(errors)
        finally:
            context.close()

    def test_builtin_report(self):
        p=self.page
        p.set_default_timeout(4200)
        nav=p.locator('#nav-annual')
        btn=lambda s:p.get_by_role('button',name=s,exact=True)
        p.locator('#nav-plugins').click()
        expect(nav).to_have_count(0)
        card=p.get_by_role('region',name='个人与双人年报',exact=True)
        expect(card).to_contain_text('内置 · 随软件更新')
        expect(card.get_by_role('button')).to_have_count(0)
        expect(card.locator('.plugin-yearline')).to_be_visible()
        voice=p.get_by_role('region',name='语音转文字',exact=True)
        expect(voice.get_by_role('button',name='在线安装')).to_be_enabled()
        toggle=card.get_by_role('switch',name='启用个人与双人年报')
        expect(toggle).not_to_be_checked()
        toggle.click()
        expect(toggle).to_be_checked()
        expect(p.locator('#nav-overview + #nav-annual + #nav-sessions')).to_be_visible()
        p.reload()
        expect(nav).to_be_visible()
        nav.click()
        expect(btn('生成个人年报')).to_be_visible()
        btn('生成个人年报').click()
        expect(p.locator('article .big')).to_have_text('54')
        self.assertTrue(p.locator('article').evaluate('''el=>getComputedStyle(el).scrollbarWidth==='none' &&
            el.scrollWidth===el.clientWidth && el.scrollHeight===el.clientHeight'''))
        p.locator('.bars button').first.click()
        expect(p.locator('.summary')).to_contain_text('1 月')
        self.verify_export('个人','54')
        for label in ('日历','作息','陪伴','每月','词语','构成','常聊'):
            btn(label).click()
            expect(p.get_by_role('article',name=label)).to_be_visible()
        p.get_by_role('article').get_by_role('button',name='双人年报').first.click()
        expect(p.locator('article .big')).to_have_text('9')
        self.svc.settings(dict(theme='dark',accent='blue'))
        self.verify_export('双人','9')
        btn('日历').click()
        btn('看当天会话').click()
        expect(p.get_by_role('dialog')).to_be_visible()
        expect(p.get_by_role('dialog')).to_contain_text('9 条消息')
        day=self.preview_requests[-1]['filter']
        self.assertEqual(day['endTime']-day['startTime'],86400000-1)
        p.keyboard.press('Escape')
        expect(p.get_by_role('dialog')).to_have_count(0)
        btn('默契').click()
        expect(p.get_by_role('article',name='默契')).to_be_visible()
        btn('预览会话').click()
        expect(p.get_by_role('dialog')).to_be_visible()
        expect(p.get_by_role('dialog')).to_contain_text('9 条消息')
        year=self.preview_requests[-1]['filter']
        self.assertEqual(year['endTime']-year['startTime'],365*86400000-1)
        p.keyboard.press('Escape')
        expect(p.get_by_role('dialog')).to_have_count(0)
        btn('导出这一年的会话').click()
        window=p.get_by_role('dialog')
        expect(window).to_contain_text('2026-01-01 00:00 至 2026-12-31 23:59')
        p.keyboard.press('Escape')
        expect(window).to_have_count(0)
        btn('保存海报').click()
        expect(p.get_by_text('年报海报已保存')).to_be_visible()
        poster,=list((self.dir/'out').glob('*.png'))
        self.assertEqual(poster.name,'2026年双人年报 - 林间.png')
        self.verify_reveal(poster)
        with Image.open(poster) as img:
            self.assertEqual(img.size,(1080,1440))
        btn('返回').click()
        expect(p.get_by_role('article',name='常聊')).to_be_visible()
        btn('返回').click()
        btn('双人年报').click()
        btn('选择好友').click()
        dialog=p.get_by_role('dialog',name='选择好友',exact=True)
        dialog.get_by_role('textbox').fill('林间')
        dialog.get_by_role('button',name='林间 demo_lin').click()
        btn('生成双人年报').click()
        expect(p.locator('article .big')).to_have_text('9')
        btn('下一章').click()
        expect(p.locator('.calendar .cell')).to_have_count(365)
        p.locator('#nav-plugins').click()
        toggle.click()
        expect(toggle).not_to_be_checked()
        expect(nav).to_have_count(0)
        p.reload()
        p.locator('#nav-plugins').click()
        expect(toggle).not_to_be_checked()
        expect(nav).to_have_count(0)
        expect(voice.get_by_role('button',name='在线安装')).to_be_enabled()
        p.locator('#nav-tasks').click()
        p.locator('[aria-label="任务分类"]').get_by_role('button',name='年报',exact=True).click()
        for file in (self.dir/'out').iterdir():
            expect(p.get_by_text(file.name,exact=True)).to_be_visible()
        expect(p.get_by_title('打开文件位置',exact=True)).to_have_count(3)
        self.assertFalse(self.errors)
