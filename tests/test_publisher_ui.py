"""Built author UI with synthetic bridge/data; no live author changes or publishing."""
import base64
import functools
import http.server
import json
import threading
import unittest
from pathlib import Path
from playwright.sync_api import expect, sync_playwright
from tests.test_resources import PNG

ROOT = Path(__file__).resolve().parents[1]


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class PublisherUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(QuietHandler, directory=str(ROOT)))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f'http://127.0.0.1:{cls.server.server_port}/ui-publisher/publisher.html'
        cls.runtime = sync_playwright().start()
        cls.browser = cls.runtime.chromium.launch(channel='msedge', headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.runtime.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def page(self, invalid=False, block_script=False, plugins=None):
        context = self.browser.new_context(viewport={'width':1120, 'height':800}, reduced_motion='reduce')
        self.addCleanup(context.close)
        page = context.new_page()
        if block_script:
            page.route('**/ui-publisher/assets/*.js', lambda route: route.abort())
        data_url = 'data:image/png;base64,' + base64.b64encode(PNG).decode('ascii')
        state={'ui_generation':1,'editor':{'title':'Synthetic notice','body':'A synthetic picture.\n\n![Synthetic picture](editor-images/synthetic.png)','days':90,'tab':'announcement'},
               'theme':'light','connection':{'status':'connected'},'job':{'status':'idle'},'notices':[],'history':[],'retired':[],'cleanup_pending':[],'setup_error':{'invalid':True} if invalid else ''}
        if plugins is not None:
            state['plugins'] = plugins
        page.add_init_script('window.__imageData=' + json.dumps(data_url) + ';window.__state=' + json.dumps(state) + r''';
          window.__calls=[];window.__imageCalls=[];window.__starts=[];window.__links=[];
          const state=window.__state;
          window.pywebview={api:{invoke:async(action,payload={})=>{
            window.__calls.push(action);
            let result={ok:true};
            if(action==='publisher_state'||action==='publisher_check')result=state;
            else if(action==='publisher_open_link')window.__links.push(payload.url);
            else if(action==='publisher_start'&&state.plugins){
              window.__starts.push(payload);
              const p=state.plugins;
              if(payload.kind==='plugins_refresh')p.loaded=true;
              if(payload.kind==='plugin_updates'){
                p.updateCheckedAt='2026-12-23T07:00:00Z';
                p.updateError=payload.auto?'插件源暂时不可用':'';
              }
              if(payload.kind==='plugin_review'){
                const row=p.reviews.find(r=>r.number===payload.number);
                p.checked={...row,revision:p.revision,name:row.title,description:'更新了 worker.py\n模型文件无变化',
                           licenseText:'请核对运行库和许可证。',size:100,sha256:'a'.repeat(64)};
              }
              state.job={status:'done',kind:payload.kind,id:'job-'+window.__starts.length,label:'已处理测试请求'};
              result=state;
            }
            else if(action==='publisher_preview_image'){
              window.__imageCalls.push(payload.source);await new Promise(resolve=>setTimeout(resolve,70));result={url:window.__imageData};
            }else if(action==='publisher_save_editor'){state.editor={...payload};}
            return {result:structuredClone(result)};
          }}};
        ''')
        page.goto(self.url)
        return page

    def test_author_update_scan_runs_once_without_interrupting_drafts(self):
        page = self.page(plugins={'loaded': False, 'revision': 4})
        page.wait_for_function('()=>window.__starts.length===1')
        self.assertEqual(page.evaluate('window.__starts'), [{'kind':'plugin_updates', 'auto':True}])
        self.assertFalse(page.locator('.pub-toast').is_visible())
        self.assertTrue(page.locator('.pub-compose textarea').is_enabled())
        page.locator('.pub-sidebar').get_by_role('button', name='插件管理', exact=True).click()
        plugins = page.locator('.pub-plugins')
        plugins.get_by_text('插件源暂时不可用', exact=True).wait_for()
        page.wait_for_function("()=>window.__starts.some(a=>a.kind==='plugins_refresh')")
        plugins.get_by_role('button',name='插件目录',exact=True).click()
        plugins.get_by_role('button',name='检查全部更新',exact=True).click()
        plugins.get_by_text('插件源暂时不可用', exact=True).wait_for(state='detached')
        self.assertEqual(page.evaluate('window.__starts'), [
            {'kind':'plugin_updates','auto':True}, {'kind':'plugins_refresh'}, {'kind':'plugin_updates'}])

    def test_plugin_version_review_links_and_voice_preview(self):
        release = 'https://github.com/demo/voice/releases/tag/v1.1.0'
        voice = dict(id='sensevoice', author='demo', status='pending', title='语音转文字', number='release:sensevoice',
                     releaseUrl=release, tag='v1.1.0', version='1.1.0', type='runtime', token='voice-v2')
        theme = dict(voice,id='mist', title='雾蓝', number=88, releaseUrl=release.replace('voice','mist'), type='theme')
        current = dict(name='语音转文字',version='1.0.0',size=107,sha256='a'*64,withdrawn=False)
        page = self.page(plugins=dict(loaded=True, revision=9, updateCheckedAt='2026-12-23T07:00:00Z',
            reviews=[theme,voice],officials=[dict(current,id='sensevoice',bundledVersion='1.0.0',canWithdraw=True)],
            entries=[dict(current,id='mist',name='雾蓝'),dict(current,id='old',name='旧主题',withdrawn=True)],
            history=[dict(voice,at='2026-12-22T00:00:00Z',action='已审核')]))
        page.set_viewport_size({'width':1000, 'height':680})
        page.locator('.pub-sidebar').get_by_role('button',name='插件管理',exact=True).click()
        plugins=page.locator('.pub-plugins')
        detail=plugins.locator('.pp-detail')
        detail.get_by_role('button',name='Issue #88',exact=True).click()
        detail.get_by_role('button',name='发布页 · v1.1.0',exact=True).click()
        self.assertEqual(page.evaluate('window.__links'), ['https://github.com/mofan6/Moect/issues/88',theme['releaseUrl']])
        plugins.get_by_role('button',name='插件目录',exact=True).click()
        entries=plugins.locator('.pp-entry')
        self.assertEqual(entries.filter(has_text='旧主题').get_by_role('button',name='检查更新').count(),0)
        for name in ('雾蓝','语音转文字'):
            entries.filter(has_text=name).get_by_role('button',name='检查更新',exact=True).click()
        self.assertEqual(page.evaluate('window.__starts'), [{'kind':'plugin_updates','id':i} for i in ('mist','sensevoice')])
        entries.filter(has_text='语音转文字').get_by_role('button',name='审核 v1.1.0',exact=True).click()
        detail.get_by_text('v1.0.0（已上架） → v1.1.0（待审核）',exact=False).wait_for()
        self.assertNotIn('release:sensevoice',plugins.inner_text())
        plugins.get_by_role('button',name='校验并预览',exact=True).click()
        detail.locator('.pp-proof').get_by_text('更新了 worker.py',exact=False).wait_for()
        detail.locator('.pp-proof').get_by_text('请核对运行库和许可证。',exact=True).wait_for()
        self.assertEqual(detail.locator('.pp-swatches').count(),0)
        plugins.get_by_role('button',name='审核通过并上架',exact=True).click()
        dialog=plugins.get_by_role('dialog')
        self.assertIn('复核 GitHub 发布页和插件包',dialog.inner_text())
        self.assertNotIn('release:sensevoice',dialog.inner_text())
        dialog.get_by_role('button',name='取消',exact=True).click()
        plugins.get_by_role('button',name='版本记录',exact=True).click()
        plugins.locator('.pp-catalog').get_by_role('button',name='发布页 · v1.1.0',exact=True).click()
        self.assertEqual(page.evaluate('window.__links.at(-1)'), release)
        self.assertNotIn('release:sensevoice',plugins.inner_text())

    def test_catalog_actions_keep_plugin_identity_and_isolate_failed_reads(self):
        common = dict(version='1.0.0', size=128, withdrawn=False, canWithdraw=True, bundledVersion='1.0.0')
        voice = dict(common, id='sensevoice', name='语音转文字', sha256='1'*64, error='云端读取失败')
        sample = dict(common, id='sample-metrics', name='统计工具', sha256='2'*64)
        third = dict(common, id='another', name='新增插件', sha256='3'*64, withdrawn=True, canWithdraw=False,
                     canPublish=True, bundledVersion='1.0.1', bundledSize=257, bundledSha256='4'*64,
                     filename='Moect-Another-1.0.1.zip')
        reviews = [dict(id=p['id'], number='release:'+p['id'], author='demo', status='pending', title=p['name'],
                        type='runtime', token=p['id']+'-v2', releaseUrl='https://github.com/demo/'+p['id']+'/releases/tag/v1.1.0',
                        version='1.1.0') for p in (voice, sample)]
        page = self.page(plugins=dict(loaded=True, revision=3, reviews=reviews, officials=[voice, sample, third],
                                      updateCheckedAt='2026-12-23T07:00:00Z'))
        page.set_viewport_size({'width':1000, 'height':680})
        page.locator('.pub-sidebar').get_by_role('button', name='插件管理', exact=True).click()
        plugins = page.locator('.pub-plugins')
        button = lambda area, label: area.get_by_role('button', name=label, exact=True)
        expect(button(plugins, '校验并预览')).to_be_disabled()
        button(plugins, '插件目录').click()
        group = lambda item: plugins.get_by_role('group', name=item['name'], exact=True)
        expect(group(voice).get_by_role('alert')).to_have_text('云端读取失败')
        expect(button(group(voice), '下架')).to_be_disabled()
        expect(button(group(voice), '检查更新')).to_be_disabled()
        button(group(sample), '检查更新').click()
        dialog = plugins.get_by_role('dialog')
        for item, action, submit in [(sample, '下架', '确认下架'), (third, '恢复上架', '确认恢复上架'),
                                     (third, '上架 v1.0.1', '选择插件包')]:
            button(group(item), action).click()
            expect(dialog).to_contain_text(item['name'])
            if submit == '选择插件包':
                expect(dialog).to_contain_text(third['filename'])
            button(dialog, submit).click()
            expect(dialog).to_have_count(0)
        button(group(sample), '审核 v1.1.0').click()
        detail = plugins.locator('.pp-detail')
        expect(detail.get_by_role('heading')).to_have_text('统计工具')
        expect(detail).to_contain_text('v1.0.0（已上架） → v1.1.0（待审核）')
        button(plugins, '校验并预览').click()
        button(plugins, '审核通过并上架').click()
        expect(dialog).to_contain_text('统计工具 · v1.1.0')
        button(dialog, '确认上架').click()
        page.wait_for_function('()=>window.__starts.length===6')
        self.assertEqual(page.evaluate('window.__starts'), [
            dict(kind='plugin_updates', id='sample-metrics'),
            dict(kind='official_withdraw', id='sample-metrics', version='1.0.0', sha256=sample['sha256']),
            dict(kind='official_restore', id='another', version='1.0.0', sha256=third['sha256']),
            dict(kind='official_publish', id='another', version='1.0.0', sha256=third['sha256']),
            dict(kind='plugin_review', number='release:sample-metrics', token='sample-metrics-v2'),
            dict(kind='plugin_publish', number='release:sample-metrics', token='sample-metrics-v2', revision=3, sha256='a'*64),
        ])

    def test_preview_image_survives_polling_typing_and_theme_changes(self):
        page = self.page()
        page.wait_for_function('()=>window.__publisherReady===true')
        page.wait_for_function("()=>document.querySelector('.pub-preview .pub-markdown img')?.naturalWidth>0")
        page.evaluate("()=>window.__originalImage=document.querySelector('.pub-preview .pub-markdown img')")
        page.wait_for_function("()=>window.__calls.filter(a=>a==='publisher_state').length>=4")
        self.assertTrue(page.evaluate('()=>window.__originalImage.isConnected'))
        self.assertEqual(page.evaluate('window.__imageCalls'), ['editor-images/synthetic.png'])
        page.locator('.pub-body-input').fill('Edited synthetic text.\n\n![Synthetic picture](editor-images/synthetic.png)')
        page.get_by_text('Edited synthetic text.', exact=True).wait_for()
        page.get_by_role('button', name='切换深色外观', exact=True).click()
        self.assertTrue(page.evaluate("()=>document.querySelector('.pub-preview .pub-markdown img')===window.__originalImage"))
        self.assertEqual(page.evaluate('window.__imageCalls'), ['editor-images/synthetic.png'])
        self.assertEqual(page.evaluate("window.__calls.filter(a=>a==='publisher_start').length"), 0)

    def test_readiness_is_sent_after_first_successful_render(self):
        page = self.page()
        page.wait_for_function("()=>window.__calls.includes('publisher_ui_ready')")
        self.assertFalse(page.locator('#publisher-boot').is_visible())
        self.assertTrue(page.locator('.pub-app').is_visible())

    def test_failed_entry_script_shows_recovery_instead_of_empty_white_window(self):
        page = self.page(block_script=True)
        page.locator('#publisher-boot-retry').wait_for()
        self.assertTrue(page.get_by_text('界面暂时未能载入', exact=True).is_visible())
        page.locator('#publisher-boot-retry').click()
        self.assertIn('publisher_reload_ui', page.evaluate('window.__calls'))

    def test_render_exception_has_recovery_and_never_publishes(self):
        page = self.page(invalid=True)
        page.locator('#publisher-boot-retry').wait_for()
        page.wait_for_function("()=>window.__calls.includes('publisher_ui_error')")
        self.assertFalse(page.evaluate('window.__publisherReady'))
        self.assertNotIn('publisher_start', page.evaluate('window.__calls'))


if __name__ == '__main__':
    unittest.main()
