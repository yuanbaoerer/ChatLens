"""Exercise the built UI with a synthetic bridge in headless Edge, no real account."""
import functools
import base64
import http.server
import json
import threading
import unittest
from pathlib import Path

from playwright.sync_api import expect,sync_playwright
from core.themes import ACCENTS,palette
from tests.test_resources import PNG

ROOT=Path(__file__).resolve().parents[1]


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self,*args):pass


class StartupTutorialUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server=http.server.ThreadingHTTPServer(('127.0.0.1',0),functools.partial(QuietHandler,directory=str(ROOT)))
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
        cls.url=f'http://127.0.0.1:{cls.server.server_port}/ui-qce/index.html'
        cls.playwright=sync_playwright().start()
        cls.browser=cls.playwright.chromium.launch(channel='msedge',headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close();cls.playwright.stop();cls.server.shutdown();cls.server.server_close();cls.thread.join()

    def page(self,seen=False,saved_account=True,online=None,images=None,read_remaining=0,assets_seen=True,reduced_motion='reduce',app_tutorial_delay=0,hold_startup=False,startup_fault=None):
        context=self.browser.new_context(viewport={'width':1080,'height':800},reduced_motion=reduced_motion)
        self.addCleanup(context.close)
        page=context.new_page()
        fixture={'seen':seen,'saved_account':saved_account,'online':online,'images':images or {},'read_remaining':read_remaining,'assets_seen':assets_seen,'app_tutorial_delay':app_tutorial_delay,'hold_startup':hold_startup,'startup_fault':startup_fault}
        if hold_startup and reduced_motion=='no-preference':
            from core.startup_cards import card_images, startup_payload
            fixture['startup']=startup_payload(card_images(ROOT/'ui-qce',palette('light','violet')))
        page.add_init_script('window.__fixture='+json.dumps(fixture)+r''';
          window.__calls=[];
          if(window.__fixture.startup_fault==='animation'){
            const animate=Element.prototype.animate;
            Element.prototype.animate=function(...args){
              if(this.closest('#startup'))throw new TypeError('Unsupported animation');
              return animate.apply(this,args);
            };
          }
          window.__imageCalls=[];window.__cachedOnly=[];window.__imageDigests=[];
          new MutationObserver((changes,observer)=>{
            if(document.querySelector('body>img[inert]')){window.__coverPainted=true;observer.disconnect()}
          }).observe(document,{childList:true,subtree:true});
          const online=window.__fixture.online||{configured:false,checking:false,initial_check_done:true,revision:0,error:'',has_update:false,unread_count:0,announcements:[],download:{status:'idle'}};
          const state={version:'1.2.0',theme:'light',accent:'violet',appearance:{},export_dir:'Synthetic exports',tasks:[],online,session_sort:{field:'lastActivity',order:'desc'},
            library:window.__fixture.saved_account?{name:'Synthetic saved account',profile:{},live:true,demo:false}:null};
          window.pywebview={api:{invoke:async(action,payload={})=>{
            window.__calls.push(action);
            if(action==='state'&&window.__fixture.startup_fault==='state'){
              delete window.__fixture.startup_fault;
              return {error:'Synthetic state unavailable'};
            }
            if(action==='window_startup')return {result:window.__fixture.startup};
            if(window.__fixture.hold_startup){
              if(action==='online_check'||action==='startup_reconnect')return new Promise(()=>{});
              if(action==='window_ready'){
                window.__homeFrame=[!!document.getElementById('nav-overview')?.getClientRects().length,
                  [...document.fonts].filter(f=>f.status==='loaded').length>=2,
                  !!document.querySelector('.app-onboarding,.notice-dialog')];
                await new Promise(done=>{window.__dismissCover=done});
              }
            }
            if(action==='tutorial_status'&&payload.kind==='app'&&window.__fixture.app_tutorial_delay)
              await new Promise(resolve=>setTimeout(resolve,window.__fixture.app_tutorial_delay));
            let result={ok:true};
            if(action==='state'){
              // An unrelated task completes while the first-run tutorial is open.
              const completed=window.__calls.filter(v=>v==='state').length>1;
              result={...state,tasks:[{id:'synthetic-export',kind:'export',status:completed?'completed':'running',title:'Synthetic export',detail:'Synthetic task finished',created_at:'2026-01-01'}]};
            }else if(action==='tutorial_status')result={seen:(payload.kind==='app'?window.__fixture.seen:window.__fixture.assets_seen)||localStorage.getItem('synthetic-tutorial-'+payload.kind)==='seen'};
            else if(action==='tutorial_seen'){localStorage.setItem('synthetic-tutorial-'+payload.kind,'seen');result={seen:true};}
            else if(action==='sessions'){await new Promise(resolve=>setTimeout(resolve,100));result=[];}
            else if(action==='mcp_config')result={command:'D:/Moect test/MoectMCP.exe',args:['--data-dir','D:/本地归档']};
            else if(action==='startup_reconnect')result=window.__fixture.seen?{job:'synthetic-reconnect'}:{skipped:true};
            else if(action==='online_status'||action==='online_check')result=online;
            else if(action==='notice_focus')result={remaining:window.__fixture.read_remaining};
            else if(action==='online_image'){
              window.__imageDigests.push(payload.digest);window.__imageCalls.push(payload.url);window.__cachedOnly.push(!!payload.cached_only);
              await new Promise(resolve=>setTimeout(resolve,70));
              result={url:window.__fixture.images[payload.url]||''};
            }
            else if(action.startsWith('window_'))result={maximized:false};
            // The real bridge serializes every response; never share mutable
            // fixture objects with React's last state snapshot.
            return {result:structuredClone(result)};
          }}};
        ''')
        page.goto(self.url)
        if not hold_startup:page.wait_for_function('()=>window.__ready===true')
        return page

    def assert_tutorial_keeps_control(self,page):
        page.wait_for_selector('.app-onboarding')
        # The old toast close button was an outside click that dismissed Radix.
        page.evaluate('''()=>{const button=document.createElement('button');button.id='synthetic-close';button.textContent='Close synthetic notification';button.style.cssText='position:fixed;right:24px;bottom:24px;z-index:2000;pointer-events:auto';button.onclick=()=>button.remove();document.body.append(button)}''')
        page.locator('#synthetic-close').click(force=True)
        self.assertTrue(page.locator('.app-onboarding').is_visible())
        next_button=page.locator('.onboarding-next');next_button.click()
        page.wait_for_function("()=>document.querySelector('.onboarding-kicker')?.textContent.includes('02 / 导出聊天')")
        self.assertEqual(page.locator('[data-qce-toaster]').count(),0)

    def test_startup_retries_a_failed_state_without_marking_the_tutorial_seen(self):
        page=self.page(hold_startup=True,reduced_motion='no-preference',startup_fault='state')
        retry=page.get_by_role('button',name='重试',exact=True)
        expect(retry).to_be_visible()
        page.wait_for_function('()=>!!window.__dismissCover',timeout=3500)
        self.assertFalse(page.evaluate("window.__calls.includes('tutorial_seen')||window.__calls.includes('startup_reconnect')"))
        self.assertFalse(page.locator('#root').evaluate('root=>root.inert'))
        page.evaluate('window.__dismissCover()')
        retry.click()
        page.wait_for_function("()=>window.__calls.filter(c=>c==='window_ready').length===2",timeout=4500)
        page.evaluate('window.__dismissCover()')
        expect(page.locator('.app-onboarding')).to_be_visible()
        self.assertEqual(page.evaluate("window.__calls.filter(c=>c==='state').length"),2)
        self.assertFalse(page.evaluate("window.__calls.includes('startup_reconnect')"))

    def test_unsupported_startup_animation_still_opens_the_overview(self):
        page=self.page(seen=True,hold_startup=True,reduced_motion='no-preference',startup_fault='animation')
        page.wait_for_function('()=>!!window.__dismissCover',timeout=4500)
        page.evaluate('window.__dismissCover()')
        page.wait_for_function('()=>window.__ready===true',timeout=3500)
        expect(page.locator('#nav-overview')).to_be_visible()
        self.assertFalse(page.locator('#root').evaluate('root=>root.inert'))
        self.assertEqual(page.locator('#startup').count(),0)

    def test_startup_unfolds_the_live_panel_without_resizing_the_document(self):
        page=self.page(seen=True,hold_startup=True,reduced_motion='no-preference')
        page.wait_for_function('()=>!!window.__dismissCover')
        page.locator('#startup .startup-center').wait_for(state='visible')
        # The native cover is still painting the progress bar. The first web frame
        # must match its 100% pose, even when a slow host delays the acknowledgement.
        self.assertTrue(page.evaluate("""async()=>{
          const bar=document.querySelector('.startup-track'),card=document.querySelector('#startup > img')
          const left=card.getBoundingClientRect().x
          await new Promise(resolve=>setTimeout(resolve,260))
          return !window.__ready && card.getBoundingClientRect().x===left &&
            bar.getBoundingClientRect().width===224 && getComputedStyle(bar).opacity==='1'
         }"""))
        self.assertTrue(page.evaluate("document.getElementById('root').inert"))
        page.evaluate("window.__dismissCover()")
        page.wait_for_function("()=>document.querySelector('[data-home-panel]').getAnimations().length>0")
        result=page.evaluate("""()=>{
          const root=document.getElementById('root'), splash=document.getElementById('startup')
          const panel=root.querySelector('[data-home-panel]'), overview=panel.querySelector('.overview-scroll')
          const avatar=panel.querySelector('[data-home-avatar]'), icon=splash.querySelector('.startup-brand')
          const nav=document.getElementById('nav-overview'), doc=document.documentElement
          const layout=()=>[doc.clientWidth,doc.scrollWidth,doc.clientHeight,doc.scrollHeight,
            root.getBoundingClientRect().y,nav.getBoundingClientRect().x,overview.getBoundingClientRect().x,overview.clientWidth]
          const baseline=layout(), clips=new Set()
          const timeline=[...splash.getAnimations({subtree:true}),...panel.getAnimations({subtree:true}),
            ...root.querySelector('[data-home-nav]').getAnimations()].filter(a=>a.effect.getTiming().fill==='both')
          const frames=[]
          for(const a of timeline)a.pause()
          for(let ms=0;ms<=820;ms+=10){
            for(const a of timeline)a.currentTime=ms
            clips.add(getComputedStyle(panel).clipPath)
            if(String(layout())!==String(baseline))frames.push([ms,...layout()])
          }
          const a=avatar.getBoundingClientRect(),b=icon.getBoundingClientRect()
          const drift=Math.hypot(a.x+a.width/2-b.x-b.width/2,a.y+a.height/2-b.y-b.height/2)
          const overlays=splash.getAnimations().length+root.getAnimations().length
          for(const anim of timeline)anim.finish()
          return {baseline,frames,drift,overlays,steps:clips.size}
        }""")
        self.assertEqual(result['baseline'][:5],[1080,1080,800,800,0])
        self.assertEqual(result['frames'],[])
        self.assertGreater(result['steps'],20)
        self.assertLess(result['drift'],1)
        self.assertEqual(result['overlays'],0)
        page.wait_for_function("()=>window.__ready&&!document.getElementById('startup')&&!document.getElementById('root').inert")
        self.assertEqual(page.evaluate("""()=>{const p=document.querySelector('.overview-scroll')
          return [document.getElementById('nav-overview').getBoundingClientRect().x,p.getBoundingClientRect().x,p.clientWidth]}"""),
          result['baseline'][5:])
        page.locator('#nav-tasks').click()

    def test_window_resize_during_startup_releases_the_live_overview(self):
        page=self.page(seen=True,hold_startup=True,reduced_motion='no-preference')
        page.wait_for_function('()=>!!window.__dismissCover')
        page.evaluate('window.__dismissCover()')
        page.wait_for_function("()=>document.querySelector('[data-home-panel]').getAnimations().length>0")
        page.set_viewport_size({'width':1062,'height':680})
        page.wait_for_function("()=>window.__ready&&!document.body.classList.contains('opening')")
        self.assertEqual(page.evaluate("""()=>[getComputedStyle(document.querySelector('[data-home-panel]')).clipPath,
          document.documentElement.scrollHeight,document.documentElement.scrollWidth]"""),['none',680,1062])
        page.locator('#nav-tasks').click()

    def test_first_frame_ready_while_background_jobs_are_pending(self):
        page=self.page(seen=True,saved_account=True,hold_startup=True)
        page.wait_for_function('()=>!!window.__dismissCover')
        self.assertEqual(page.evaluate('window.__homeFrame'),[True,True,False])
        self.assertIn('online_check',page.evaluate('window.__calls'))
        self.assertIn('startup_reconnect',page.evaluate('window.__calls'))
        self.assertFalse(page.evaluate('!!window.__ready'))
        page.evaluate('window.__dismissCover()')
        page.wait_for_function('()=>window.__ready===true')
        self.assertEqual(page.evaluate("window.__calls.filter(v=>v==='window_ready').length"),1)

    def test_first_run_tutorial_only_starts_after_cover_is_gone(self):
        page=self.page(seen=False,saved_account=False,hold_startup=True)
        page.wait_for_function('()=>!!window.__dismissCover')
        self.assertEqual(page.evaluate('window.__homeFrame'),[True,True,False])
        self.assertNotIn('tutorial_seen',page.evaluate('window.__calls'))
        page.evaluate('window.__dismissCover()')
        page.locator('.app-onboarding').wait_for(state='visible')

    def test_clean_and_inherited_first_launch_stay_manual_after_finishing_or_reloading_tutorial(self):
        for saved in (False,True):
            with self.subTest(saved_account=saved):
                page=self.page(saved_account=saved)
                self.assert_tutorial_keeps_control(page)
                page.wait_for_function("()=>window.__calls.filter(v=>v==='state').length>=2")
                self.assertEqual(page.locator('[data-qce-toaster]').count(),0)
                self.assertEqual(page.evaluate("window.__calls.filter(v=>v==='startup_reconnect').length"),0)
                for _ in range(4):page.locator('.onboarding-next').click()
                page.wait_for_selector('.app-onboarding',state='detached')
                self.assertEqual(page.evaluate("window.__calls.filter(v=>v==='startup_reconnect').length"),0)
                page.reload();page.wait_for_function('()=>window.__ready===true')
                self.assertEqual(page.locator('.app-onboarding').count(),0)
                self.assertEqual(page.get_by_text('正在自动重新连接并整理微信',exact=True).count(),0)

    def test_returning_user_reconnects_and_replaying_tutorial_hides_notifications(self):
        page=self.page(seen=True)
        page.wait_for_function("()=>window.__calls.includes('startup_reconnect')")
        self.assertEqual(page.locator('.app-onboarding').count(),0)
        page.wait_for_selector('[data-qce-toaster]')
        page.evaluate("window.__wce.setTab('settings')")
        page.get_by_role('button',name='重新播放入门教程',exact=True).click()
        self.assert_tutorial_keeps_control(page)
        self.assertEqual(page.evaluate("window.__calls.filter(v=>v==='startup_reconnect').length"),1)

    def test_startup_reads_once_and_replay_begins_on_first_slide(self):
        page=self.page(seen=False, reduced_motion='no-preference')
        first=page.locator('.app-onboarding')
        expect(first).to_be_visible()
        page.wait_for_function("()=>document.fonts.status==='loaded' && document.querySelector('.app-onboarding:not([data-preparing])')")
        self.assertEqual(page.evaluate("window.__calls.filter(v=>v==='tutorial_status').length"),1)
        first.locator('.onboarding-next').click()
        expect(first.locator('.onboarding-kicker')).to_contain_text('02 /')
        first.locator('.onboarding-skip').click()
        page.locator('#nav-settings').click()
        page.get_by_role('button',name='重新播放入门教程',exact=True).click()
        expect(first.locator('.onboarding-kicker')).to_contain_text('01 /')
        self.assertNotIn('startup_reconnect',page.evaluate('window.__calls'))

    def test_resource_guides_finish_before_loading_the_initial_list(self):
        page=self.page(seen=True,assets_seen=False,reduced_motion='no-preference')
        for kind in ('moments','stickers','favorites'):
            count=page.evaluate("window.__calls.filter(a=>a==='account_assets').length")
            page.locator('#nav-'+kind).click()
            guide=page.locator('.asset-tutorial')
            expect(guide).to_be_visible()
            page.wait_for_function("""()=>{
              const cards=Array.from(document.querySelectorAll('.asset-tutorial:not([data-preparing]) .tutorial-step'))
              return cards.length===3 && cards.every(card=>getComputedStyle(card).opacity==='1')
            }""")
            self.assertEqual(page.evaluate("window.__calls.filter(a=>a==='account_assets').length"),count)
            guide.get_by_role('button',name='关闭教程',exact=True).click()
            page.wait_for_function("count=>window.__calls.filter(a=>a==='account_assets').length>count",arg=count)

    def test_resource_tutorial_waits_for_startup_decision_without_marking_an_unseen_page(self):
        page=self.page(saved_account=False,assets_seen=False,app_tutorial_delay=700)
        page.evaluate("window.__wce.setTab('moments')")
        page.wait_for_selector('.app-onboarding')
        self.assertEqual(page.locator('.asset-tutorial').count(),0)
        self.assertIsNone(page.evaluate("localStorage.getItem('synthetic-tutorial-moments')"))
        page.locator('.onboarding-skip').click()
        page.wait_for_selector('.app-onboarding',state='detached')
        page.wait_for_selector('.asset-tutorial')
        self.assertEqual(page.evaluate("localStorage.getItem('synthetic-tutorial-moments')"),'seen')

    def test_mcp_refresh_notice_navigates_only_and_expires(self):
        page=self.page(seen=True)
        page.evaluate("""() => {
            const invoke = window.pywebview.api.invoke
            window.__request='synthetic'
            window.pywebview.api.invoke=async(action,payload)=>{
                const response=await invoke(action,payload)
                if(action==='state')response.result.mcp_refresh_request=window.__request
                return response
            }
        }""")
        toaster=page.locator('[data-qce-toaster]')
        action=toaster.get_by_role('button',name='去会话页',exact=True)
        expect(action).to_be_visible()
        page.evaluate("window.__request=null")
        expect(action).to_have_count(0)
        page.evaluate("window.__request='next'")
        action.click()
        expect(page.locator('button[title="重新连接并整理微信"]')).to_be_visible()
        self.assertFalse(page.evaluate("window.__calls.includes('reconnect')"))

    def test_mcp_help_is_manual_full_window_and_copies_the_local_config(self):
        page=self.page(seen=True)
        page.context.grant_permissions(['clipboard-read','clipboard-write'])
        page.get_by_role('button',name='设置',exact=True).click()
        trigger=page.locator('.settings-help').get_by_role('button',name='MCP接口教程',exact=True)
        dialog=page.get_by_role('dialog',name='MCP接口教程',exact=True)
        expect(trigger).to_be_visible()
        expect(dialog).to_have_count(0)
        self.assertFalse(page.evaluate("window.__calls.includes('mcp_config')"))

        trigger.click()
        expect(dialog).to_be_visible()
        self.assertEqual(dialog.bounding_box(),{'x':0,'y':0,'width':1080,'height':800})
        dialog.get_by_role('button',name='复制配置',exact=True).click()
        expect(dialog.get_by_role('status')).to_have_text('已复制')
        config=json.loads(page.evaluate('navigator.clipboard.readText()'))['mcpServers']['moect']
        self.assertEqual(config,{'command':'D:/Moect test/MoectMCP.exe','args':['--data-dir','D:/本地归档']})

        page.keyboard.press('Escape')
        expect(dialog).to_have_count(0)
        expect(trigger).to_be_focused()
        trigger.click()
        dialog.get_by_role('button',name='返回设置',exact=True).click()
        expect(dialog).to_have_count(0)
        expect(trigger).to_be_focused()

        trigger.click()
        page.evaluate("window.__wce.setTab('tasks')")
        expect(dialog).to_have_count(0)
        page.get_by_role('button',name='设置',exact=True).click()
        expect(trigger).to_be_visible()
        expect(dialog).to_have_count(0)

    def test_new_guide_covers_button_roles_and_page_guides_show_once_with_replay(self):
        page=self.page(saved_account=True,assets_seen=False)
        page.set_viewport_size({'width':1062,'height':720})
        page.wait_for_selector('.app-onboarding')
        for index in range(5):
            page.wait_for_function('(n)=>document.querySelector(".onboarding-kicker")?.textContent.startsWith(String(n+1).padStart(2,"0"))',arg=index)
            page.wait_for_function('()=>Number(getComputedStyle(document.querySelector(".onboarding-slide")).opacity)===1')
            self.assertFalse(page.locator('.onboarding-slide').evaluate('el=>el.scrollWidth>el.clientWidth'))
            button=page.locator('.onboarding-next').bounding_box()
            self.assertLessEqual(button['y']+button['height'],720)
            self.assertNotIn('恢复图片读取',page.locator('.onboarding-slide').inner_text())
            if index==2:
                guide=page.locator('.onboarding-scene .tutorial-button-guide')
                for name in ('重新连接并整理','刷新资源快照'):
                    self.assertEqual(guide.get_by_role('heading',name=name,exact=True).count(),1)
            page.locator('.onboarding-next').click()
        page.wait_for_selector('.app-onboarding',state='detached')
        self.assertNotIn('startup_reconnect',page.evaluate('window.__calls'))
        for kind in ('moments','stickers','favorites'):
            page.evaluate('(kind)=>window.__wce.setTab(kind)',kind)
            tutorial=page.locator('.asset-tutorial');tutorial.wait_for()
            guide=tutorial.locator('.tutorial-button-guide')
            self.assertEqual(guide.get_by_role('heading',name='刷新资源快照',exact=True).count(),1)
            if kind=='stickers':
                self.assertEqual(guide.get_by_role('heading',name='缓存所选表情资源',exact=True).count(),1)
            self.assertNotIn('恢复图片读取',tutorial.inner_text())
            self.assertEqual(page.locator('[data-qce-toaster]').count(),0)
            self.assertFalse(page.locator('.tutorial-main').evaluate('el=>el.scrollHeight>el.clientHeight+1'))
            tutorial.get_by_role('button',name='知道了',exact=True).click()
            tutorial.wait_for(state='detached')
            page.evaluate("window.__wce.setTab('overview')")
            page.wait_for_selector('.asset-page',state='detached')
            page.evaluate('(kind)=>window.__wce.setTab(kind)',kind)
            page.wait_for_selector('.asset-page')
            self.assertEqual(tutorial.count(),0)
            page.get_by_role('button',name='新手教程',exact=True).click()
            tutorial.wait_for()
            tutorial.get_by_role('button',name='关闭教程',exact=True).click()
            tutorial.wait_for(state='detached')
        page.reload();page.wait_for_function('()=>window.__ready===true')
        self.assertEqual(page.locator('.app-onboarding').count(),0)

    def test_page_guide_defers_announcements_until_closed(self):
        online=self.online(notices=False)
        page=self.page(seen=True,saved_account=False,online=online,assets_seen=False)
        page.evaluate("window.__wce.setTab('moments')")
        page.wait_for_selector('.asset-tutorial')
        page.evaluate('''()=>{const online=window.__fixture.online;
          online.announcements=[{id:'during-tutorial',title:'Synthetic notice',body:'Synthetic body',published_at:'2026-01-01',read:false}];
          online.unread_count=1;online.revision++;}''')
        page.wait_for_function('()=>window.__wce.state.online.revision===2')
        self.assertEqual(page.locator('.notice-dialog').count(),0)
        page.locator('.asset-tutorial').get_by_role('button',name='知道了',exact=True).click()
        page.wait_for_selector('.notice-dialog')

    def test_animated_page_changes_do_not_create_a_horizontal_scrollbar(self):
        page=self.page(reduced_motion='no-preference')
        page.wait_for_selector('.app-onboarding')
        for selector in ('.onboarding-next','.onboarding-prev'):
            page.locator(selector).click()
            samples=page.evaluate('''async()=>{const samples=[],end=performance.now()+650;
              while(performance.now()<end){await new Promise(requestAnimationFrame);
                const stage=document.querySelector('.onboarding-stage');
                samples.push({gutter:stage.offsetHeight-stage.clientHeight,transform:getComputedStyle(stage.querySelector('.onboarding-slide')).transform});}
              return samples;}''')
            self.assertTrue(any(row['transform'] not in ('none','matrix(1, 0, 0, 1, 0, 0)') for row in samples))
            self.assertTrue(all(row['gutter']==0 for row in samples),samples)

    def online(self,newer=True,notices=False):
        notice={'id':'synthetic-notice','title':'Synthetic announcement','body':'A synthetic announcement.','published_at':'2026-01-01T00:00:00Z','read':False}
        return {'configured':True,'checking':False,'initial_check_done':True,'revision':1,'error':'','checked_at':'2026-01-01T00:00:00Z',
                'has_update':newer,'latest_version':'1.2.1' if newer else '1.2.0','unread_count':int(notices),'announcements':[notice] if notices else [],
                'release':{'version':'1.2.1','notes':'Synthetic update'} if newer else None,'install_mode':'source','download':{'status':'idle'}}

    def test_updates_never_open_automatically_and_equal_versions_have_no_badge(self):
        for newer in (False,True):
            with self.subTest(newer=newer):
                page=self.page(seen=True,saved_account=False,online=self.online(newer=newer))
                page.wait_for_selector('.online-update-shortcut')
                page.wait_for_function("()=>window.__calls.includes('online_check')&&window.__calls.includes('online_status')")
                calls=page.evaluate("window.__calls")
                self.assertEqual(calls.count('online_check'),1)
                self.assertEqual(calls.count('online_status'),1)
                self.assertEqual(page.locator('.online-update-shortcut.available').count(),int(newer))
                self.assertEqual(page.locator('.online-update-dot').count(),int(newer))
                self.assertEqual(page.locator('.online-update-shortcut').inner_text(),'')
                self.assertEqual(page.get_by_role('dialog').count(),0)
                if newer:
                    page.locator('.online-update-shortcut').click()
                    page.wait_for_selector('.update-dialog')
                    self.assertEqual(page.get_by_role('dialog').count(),1)

    def test_announcement_popup_and_manual_update_details_are_serialized(self):
        page=self.page(seen=True,saved_account=False,online=self.online(notices=True))
        page.wait_for_selector('.notice-dialog')
        self.assertEqual(page.locator('.update-dialog').count(),0)
        self.assertEqual(page.get_by_role('dialog').count(),1)
        page.locator('.notice-dialog').get_by_role('button',name='关闭',exact=True).click()
        self.assertEqual(page.locator('.update-dialog').count(),0)
        page.wait_for_selector('.notice-dialog',state='detached')
        page.locator('.online-update-shortcut').click();page.wait_for_selector('.update-dialog')
        page.evaluate("()=>{const online=window.__fixture.online;online.announcements.push({...online.announcements[0],id:'synthetic-later',title:'Later synthetic announcement'});online.unread_count++;online.revision++}")
        page.wait_for_function("()=>window.__wce.state.online.revision===2")
        self.assertEqual(page.locator('.notice-dialog').count(),0)
        self.assertEqual(page.get_by_role('dialog').count(),1)
        page.locator('.update-dialog').get_by_role('button',name='关闭',exact=True).click()
        page.wait_for_selector('.notice-dialog')
        self.assertEqual(page.locator('.update-dialog').count(),0)
        self.assertEqual(page.get_by_role('dialog').count(),1)

    def test_first_and_repeat_dialog_start_on_first_frame_and_can_be_cancelled(self):
        page=self.page(seen=True,saved_account=False,reduced_motion='no-preference')
        button=page.locator('.online-update-shortcut')
        for attempt in range(2):
            with self.subTest(attempt=attempt):
                button.evaluate('''button=>{
                  window.__opening=new Promise(resolve=>button.addEventListener('click',()=>{
                    requestAnimationFrame(()=>{
                      const dialog=document.querySelector('.update-dialog[data-state=open]')
                      const overlay=document.querySelector('[data-moect-window-overlay][data-state=open]')
                      const active=(node,property)=>node?.getAnimations().some(a=>a.transitionProperty===property)
                      resolve([active(dialog,'scale'),active(overlay,'opacity')])
                    })
                  },{capture:true,once:true}))
                }''')
                button.click()
                self.assertEqual(page.evaluate('window.__opening'),[True,True])
                self.assertEqual(page.locator('#dialog-warmup').count(),0)
                page.keyboard.press('Escape')
                page.locator('[data-moect-window-overlay]').wait_for(state='detached')
                self.assertEqual(page.locator('.update-dialog').count(),0)

    def test_startup_announcement_reuses_button_opening_animation(self):
        page=self.page(seen=True,saved_account=False,online=self.online(notices=True),reduced_motion='no-preference')
        page.add_init_script('''
          window.__announcementAnimations=[];
          document.addEventListener('transitionrun',event=>{
            const dialog=event.target;
            if(event.propertyName!=='scale'||!dialog.matches('.notice-dialog[data-state="open"]'))return;
            const transition=dialog.getAnimations().find(animation=>animation.transitionProperty==='scale');
            window.__announcementAnimations.push({warming:!!document.getElementById('dialog-warmup'),
              duration:transition.effect.getTiming().duration,
              keyframes:transition.effect.getKeyframes().map(({scale,easing})=>[scale,easing])});
          });
        ''')
        page.reload()
        page.wait_for_function('()=>window.__announcementAnimations.length===1')
        dialog=page.get_by_role('dialog',name='Moect 公告',exact=True)
        dialog.get_by_role('button',name='关闭',exact=True).click()
        dialog.wait_for(state='detached')
        page.get_by_role('button',name='公告',exact=True).click()
        page.wait_for_function('()=>window.__announcementAnimations.length===2')
        automatic,manual=page.evaluate('window.__announcementAnimations')
        self.assertFalse(automatic['warming'])
        self.assertEqual(automatic,manual)
        self.assertLess(float(automatic['keyframes'][0][0]),.95)

    def test_update_dot_follows_every_theme_and_footer_centers_remain_equidistant(self):
        page=self.page(seen=True,saved_account=False,online=self.online())
        page.wait_for_selector('.online-update-dot')
        for width in (1000,1080,1600):
            page.set_viewport_size({'width':width,'height':800})
            for mode in ('light','dark'):
                for accent,*_ in ACCENTS:
                    with self.subTest(width=width,mode=mode,accent=accent):
                        metrics=page.evaluate('''({mode,colors})=>{
                      document.documentElement.classList.toggle('dark',mode==='dark');
                      for(const [key,value] of Object.entries(colors))document.documentElement.style.setProperty('--'+key,value);
                      const selectors=['.online-update-shortcut','.online-notice-shortcut','.sidebar-theme-shortcut'];
                      const buttons=selectors.map(s=>document.querySelector(s).getBoundingClientRect());
                      const dot=document.querySelector('.online-update-dot');const point=dot.getBoundingClientRect();
                      const icon=document.querySelector('.online-update-shortcut svg').getBoundingClientRect();
                      const reference=document.createElement('span');reference.style.backgroundColor=colors.primary;document.body.append(reference);
                      const colorMatches=getComputedStyle(dot).backgroundColor===getComputedStyle(reference).backgroundColor;reference.remove();
                      return {colorMatches,iconWidth:icon.width,dotWidth:point.width,dotHeight:point.height,
                        topRight:point.x>buttons[0].x+buttons[0].width/2&&point.y<buttons[0].y+buttons[0].height/2,
                        contained:point.right<=buttons[0].right&&point.top>=buttons[0].top&&icon.left>=buttons[0].left,
                        insideWindow:buttons[0].left>=0,overlap:buttons[0].right>buttons[1].left,
                        centers:buttons.map(b=>b.x+b.width/2)};
                    }''',{'mode':mode,'colors':palette(mode,accent)})
                        self.assertTrue(metrics['colorMatches']);self.assertTrue(metrics['topRight'])
                        self.assertEqual(metrics['dotWidth'],6);self.assertEqual(metrics['dotHeight'],6)
                        self.assertEqual(metrics['iconWidth'],16)
                        self.assertTrue(metrics['contained']);self.assertTrue(metrics['insideWindow'])
                        self.assertFalse(metrics['overlap'])
                        a,b,c=metrics['centers'];self.assertAlmostEqual(b-a,c-b,delta=1)

    def test_empty_notice_dialog_selects_first_notice_when_refresh_finishes(self):
        page=self.page(seen=True,saved_account=False,online=self.online(notices=False))
        page.locator('.online-notice-shortcut').click()
        dialog=page.locator('.notice-dialog')
        expect(dialog.locator('.online-empty')).to_be_visible()
        page.evaluate('online=>Object.assign(window.__fixture.online,online)',self.online(notices=True))
        dialog.get_by_role('button',name='刷新',exact=True).click()
        expect(dialog.locator('article h2')).to_have_text('Synthetic announcement')
        page.wait_for_function("()=>window.__calls.includes('notice_focus')")
        self.assertEqual(page.get_by_role('dialog').count(),1)

    def test_notice_images_with_one_url_follow_selected_digest_and_refresh(self):
        online=self.online(notices=True)
        source='https://updates.example.invalid/reused.png'
        first=online['announcements'][0]
        first.update(body='![cover]('+source+')',assets={source:'a'*64})
        online['announcements'].append(dict(first,id='other',title='Other notice',assets={source:'b'*64}))
        online['unread_count']=2
        image='data:image/png;base64,'+base64.b64encode(PNG).decode('ascii')
        page=self.page(seen=True,saved_account=False,online=online,images={source:image})
        dialog=page.locator('.notice-dialog')
        picture=dialog.locator('article img')
        expect(picture).to_be_visible()
        dialog.locator('nav').get_by_text('Other notice',exact=True).click()
        expect(dialog.locator('article h2')).to_have_text('Other notice')
        expect(picture).to_be_visible()
        self.assertEqual(page.evaluate('window.__imageDigests'),['a'*64,'b'*64])
        page.evaluate('url=>window.__fixture.online.announcements[1].assets[url]="c".repeat(64)',source)
        dialog.get_by_role('button',name='刷新',exact=True).click()
        page.wait_for_function("()=>window.__imageDigests.length===3",timeout=3000)
        expect(picture).to_be_visible()
        self.assertEqual(page.evaluate('window.__imageDigests'),['a'*64,'b'*64,'c'*64])

    def test_first_notice_uses_only_cached_cover_before_click_and_reuses_it(self):
        online=self.online(notices=True)
        source='https://updates.example.invalid/preview.png'
        online['announcements'][0].update(read=True,body='![cover]('+source+')',assets={source:'a'*64})
        online['unread_count']=0
        data_url='data:image/png;base64,'+base64.b64encode(PNG).decode('ascii')
        page=self.page(seen=True,saved_account=False,online=online,images={source:data_url},reduced_motion='no-preference')
        page.wait_for_function("()=>window.__coverPainted&&!document.querySelector('body>img[inert]')")
        self.assertEqual(page.evaluate("window.__cachedOnly"),[True])
        self.assertEqual(page.evaluate("window.__calls.filter(a=>a==='notice_focus'||a==='notice_read')"),[])
        for _ in range(2):
            page.locator('.online-notice-shortcut').click()
            picture=page.locator('.notice-dialog .online-markdown img')
            picture.wait_for(state='attached')
            self.assertEqual(picture.get_attribute('src'),data_url)
            page.keyboard.press('Escape')
            page.locator('.notice-dialog').wait_for(state='detached')
        self.assertEqual(page.evaluate('window.__imageCalls'),[source])

    def test_new_notice_waits_for_opening_spring_before_inserting_picture(self):
        online=self.online(notices=True)
        source='https://updates.example.invalid/uncached.png'
        online['announcements'][0].update(body='![cover]('+source+')',assets={source:'b'*64})
        image='data:image/png;base64,'+base64.b64encode(PNG).decode('ascii')
        page=self.page(seen=True,saved_account=False,online=online,images={source:image},reduced_motion='no-preference')
        page.locator('.notice-dialog .online-markdown img').wait_for(state='attached')
        self.assertEqual(page.evaluate("window.__cachedOnly"),[False])
        self.assertFalse(page.evaluate("""document.querySelector('.notice-dialog').getAnimations()
          .some(a=>a.transitionProperty==='scale'&&a.playState==='running')"""))

    def test_announcement_image_survives_read_timer_and_status_refresh_without_remounting(self):
        online=self.online(notices=True)
        source='https://updates.example.invalid/synthetic-image.png'
        online['announcements'][0]['body']='A synthetic image announcement.\n\n![Synthetic picture]('+source+')'
        data_url='data:image/png;base64,'+base64.b64encode(PNG).decode('ascii')
        page=self.page(seen=True,saved_account=False,online=online,images={source:data_url},read_remaining=2)
        page.wait_for_selector('.notice-dialog .online-markdown img')
        page.wait_for_function("()=>document.querySelector('.notice-dialog .online-markdown img')?.naturalWidth>0")
        page.evaluate("()=>window.__originalAnnouncementImage=document.querySelector('.notice-dialog .online-markdown img')")
        page.wait_for_function("()=>[...document.querySelectorAll('.notice-dialog footer button')].some(b=>b.textContent==='知道了'&&!b.disabled)")
        self.assertTrue(page.evaluate('()=>window.__originalAnnouncementImage.isConnected'))
        self.assertEqual(page.evaluate('window.__imageCalls'),[source])
        for _ in range(3):
            before=page.evaluate("window.__calls.filter(v=>v==='online_status').length")
            page.evaluate('()=>window.__fixture.online.revision++')
            page.wait_for_function("before=>window.__calls.filter(v=>v==='online_status').length>before",arg=before)
            self.assertTrue(page.evaluate("()=>document.querySelector('.notice-dialog .online-markdown img')===window.__originalAnnouncementImage"))
            self.assertEqual(page.evaluate('window.__imageCalls'),[source])
        # Editing nearby Markdown must also retain an unchanged image, even
        # though the Markdown itself now needs to render again.
        page.evaluate("body=>{window.__fixture.online.announcements[0].body=body;window.__fixture.online.revision++}",'Updated synthetic text.\n\n![Synthetic picture]('+source+')')
        page.get_by_text('Updated synthetic text.',exact=True).wait_for()
        self.assertTrue(page.evaluate("()=>document.querySelector('.notice-dialog .online-markdown img')===window.__originalAnnouncementImage"))
        self.assertEqual(page.evaluate('window.__imageCalls'),[source])


if __name__=='__main__':unittest.main()
