"""Exercise the built Moments task popover with synthetic rows and a fake bridge."""
import unittest

from playwright.sync_api import expect

from tests import test_release125_ui as harness


class MomentMonthsUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        harness.Release125UiTests.setUpClass()

    @classmethod
    def tearDownClass(cls):
        harness.Release125UiTests.tearDownClass()

    def app(self, *, bottom=False, refresh=False, fail_once=False, hold=False):
        case = harness.Release125UiTests()
        self.addCleanup(case.doCleanups)
        tasks = [dict(id=f'pad-{i}', title=f'合成任务 {i}', status='completed', kind='connect')
                 for i in range(7 if bottom else 0)]
        tasks.append(dict(id='months', kind='refresh_assets' if refresh else 'export',
                          title='合成朋友圈任务', category='moments', format='moments', status='completed',
                          has_moment_months=True, resource_summary=dict(available=720, missing=72)))
        page, errors = case.app(tasks=tasks, viewport={'width':720, 'height':460} if bottom else None)
        if hold:
            page.emulate_media(reduced_motion='no-preference')
            page.reload()
        page.evaluate("""([failOnce,hold])=>{
          const original=window.pywebview.api.invoke
          window.__monthRequests=[]
          window.pywebview.api.invoke=async(action,payload)=>{
            if(action!=='task_moment_months')return original(action,payload)
            window.__monthRequests.push(payload)
            if(hold)await new Promise(resolve=>window.__finishMonths=resolve)
            if(failOnce&&window.__monthRequests.length===1)return {error:'synthetic error'}
            return {result:Array.from({length:24},(_,i)=>({
              month:new Date(Date.UTC(2026,10-i,1)).toISOString().slice(0,7),
              hd:10,thumbnail:20,missing:3
            }))}
          }
        }""",[fail_once,hold])
        page.locator('#nav-tasks').click()
        trigger = page.get_by_role('button',name='朋友圈图片缓存' if refresh else '资源导出详情',exact=True)
        expect(trigger).to_have_count(1)
        popup = page.get_by_role('dialog',name='朋友圈图片详情',exact=True)
        toggle = popup.get_by_role('button',name='按月查看图片',exact=True)
        table = popup.get_by_role('table',name='每月图片数量',exact=True)
        return page, errors, trigger, popup, toggle, table

    def test_hover_expand_scroll_close_and_reopen_without_refetching(self):
        page, errors, trigger, popup, toggle, table = self.app()
        trigger.hover()
        expect(popup).to_contain_text('已导出 720 个资源')
        expect(toggle).to_have_attribute('aria-expanded','false')
        expect(table).to_have_count(0)
        self.assertEqual(page.evaluate('window.__monthRequests'),[])
        # Moving from the question mark into the card must cancel its hover timeout.
        toggle.hover()
        page.evaluate('()=>new Promise(resolve=>setTimeout(resolve,300))')
        expect(toggle).to_be_visible()
        toggle.click()
        expect(toggle).to_have_attribute('aria-expanded','true')
        rows = table.locator('tbody tr')
        expect(rows).to_have_count(24)
        self.assertEqual(table.get_by_role('columnheader').all_inner_texts(), ['月份','高清图','缩略图','缺失'])
        self.assertEqual(rows.first.locator('th,td').all_inner_texts(), ['2026-11','10','20','3'])
        expect(rows.last).to_contain_text('2024-12')
        expect(rows.last).not_to_be_in_viewport()
        table.locator('..').hover()
        page.mouse.wheel(0,2000)
        expect(rows.last).to_be_in_viewport()
        expect(table.get_by_role('columnheader', name='月份')).to_be_in_viewport()
        toggle.click()
        expect(table).to_have_count(0)
        toggle.click()
        expect(table).to_be_visible()
        page.mouse.click(850,450)  # Empty area in the task pane.
        expect(popup).to_have_count(0)
        trigger.click()
        expect(toggle).to_have_attribute('aria-expanded','false')
        toggle.click()
        expect(rows).to_have_count(24)
        self.assertEqual(page.evaluate('window.__monthRequests'),[{'id':'months'}])
        page.keyboard.press('Escape')
        expect(popup).to_have_count(0)
        self.assertEqual(errors,[])

    def test_delayed_first_read_keeps_card_collapsed_until_rows_arrive(self):
        page, errors, trigger, popup, toggle, table = self.app(hold=True)
        trigger.click()
        expect(toggle).to_be_visible()
        card = popup.locator('.task-resource-popover')
        height = card.evaluate("el=>el.offsetHeight")
        toggle.click()
        expect(toggle).to_have_attribute('aria-busy','true')
        expect(toggle).to_have_attribute('aria-expanded','false')
        expect(toggle.get_by_role('status')).to_contain_text('正在读取')
        expect(table).to_have_count(0)
        self.assertEqual(card.evaluate("el=>el.offsetHeight"), height)
        page.wait_for_function("typeof window.__finishMonths==='function'")
        page.evaluate("window.__finishMonths()")
        expect(toggle).to_have_attribute('aria-expanded','true')
        expect(table.locator('tbody tr')).to_have_count(24)
        expect(toggle).to_have_attribute('aria-busy','false')
        self.assertEqual(errors, [])

    def test_close_during_first_read_does_not_reopen_or_duplicate_requests(self):
        page, errors, trigger, popup, toggle, table = self.app(hold=True)
        trigger.click()
        toggle.click()
        page.wait_for_function("typeof window.__finishMonths==='function'")
        toggle.click()
        expect(toggle).to_have_attribute('aria-busy','false')
        page.keyboard.press('Escape')
        expect(popup).to_have_count(0)
        page.evaluate("window.__finishMonths()")
        trigger.click()
        expect(toggle).to_have_attribute('aria-expanded','false')
        expect(table).to_have_count(0)
        toggle.click()
        expect(table.locator('tbody tr')).to_have_count(24)
        self.assertEqual(page.evaluate('window.__monthRequests'),[{'id':'months'}])
        self.assertEqual(errors, [])

    def test_narrow_bottom_row_stays_in_view_and_dismisses_on_leave(self):
        page, errors, trigger, popup, toggle, table = self.app(bottom=True)
        trigger.evaluate("el=>el.scrollIntoView({block:'end'})")
        trigger.hover()
        expect(toggle).to_be_visible()
        self.assertGreater(trigger.bounding_box()['y'],page.viewport_size['height']*.7)
        page.mouse.move(10,10)
        expect(popup).to_have_count(0)
        trigger.hover()
        toggle.click()
        expect(table.locator('tbody tr')).to_have_count(24)
        expect(table.get_by_role('rowheader',name='2026-11')).to_be_in_viewport()
        card = popup.locator('.task-resource-popover')
        expect(card).to_be_in_viewport(ratio=.99)
        self.assertFalse(card.evaluate('el=>el.scrollWidth>el.clientWidth+1'))
        table.locator('..').hover()
        page.mouse.wheel(0,2000)
        expect(table.get_by_role('rowheader',name='2024-12')).to_be_in_viewport()
        expect(card).to_be_in_viewport(ratio=.99)
        self.assertEqual(errors,[])

    def test_snapshot_summary_and_retry_with_keyboard(self):
        page, errors, trigger, popup, toggle, table = self.app(refresh=True,fail_once=True)
        trigger.press('Enter')
        expect(toggle).to_have_attribute('aria-expanded','false')
        expect(popup).not_to_contain_text('已导出')
        toggle.press('Enter')
        failure = popup.get_by_role('alert')
        expect(failure).to_contain_text('图片统计读取失败')
        failure.get_by_role('button',name='重试',exact=True).click()
        expect(table.locator('tbody tr')).to_have_count(24)
        expect(failure).to_have_count(0)
        self.assertEqual(page.evaluate('window.__monthRequests'),[{'id':'months'}]*2)
        self.assertEqual(errors,[])
