"""Offline annual export using only demo sessions and temporary directories."""
import base64
import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import annual_html
from core.service import Service
from core.themes import ACCENT_IDS, palette


ROOT = Path(__file__).resolve().parents[1]


class AnnualHtmlTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        svc = self.svc = Service(ROOT/'ui', self.root/'state')
        self.addCleanup(svc.shutdown)
        self.scope = svc.demo()['session_scope']
        svc.settings(dict(annual_enabled=True))
        self.output = self.root/'导出文件'
        svc.config['export_dir'] = str(self.output)
        self.assets = self.root/'ui-qce'/'annual'
        self.assets.mkdir(parents=True)
        for name in ('report.js', 'report.css'):
            shutil.copyfile(ROOT/'frontend'/'src'/'annual'/name, self.assets/name)
        svc.assets = self.root/'ui'

    def generate(self, friend=None):
        return self.svc.call('annual_report', dict(scope=self.scope, year=2026,
                             mode='pair' if friend else 'personal', session=friend))

    def export(self, current, **kwargs):
        request = dict(scope=self.scope, reportId=current['reportId']) | kwargs
        result = self.svc.call('annual_export', request)
        return self.output/result['name']

    def data(self, file):
        html = file.read_text(encoding='utf-8')
        script = html.split('<script type="module">')[1].split('</script>')[0]
        digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        self.assertIn(f"default-src 'none'; script-src 'sha256-{digest}'", html)
        self.assertNotIn('<script src=', html)
        self.assertNotIn('<link rel="stylesheet"', html)
        raw = html.split('<script type="application/json" id="data">')[1].split('</script>')[0]
        for value in ('username', 'reportId', 'demo_lin', 'demo_chen', '@chatroom',
                      '最近很想把这些小小的日常好好留下来', 'scope', '<'):
            self.assertNotIn(value, raw)
        return json.loads(raw)

    def test_back_to_personal_keeps_snapshot_and_never_reads_messages_again(self):
        personal = self.generate()
        pair = self.generate('demo_lin')
        personal['total'] = 9999
        with patch.object(self.svc, 'read_archive', side_effect=AssertionError('unexpected read')):
            first = self.export(pair)
            self.assertEqual(first.name, '2026年双人年报 - 林间.html')
            self.assertEqual(self.svc.state()['tasks'][0]['title'], first.name)
            data = self.data(first)
            self.assertEqual(data['display'], '林间')
            self.assertEqual(data['fileStem'], first.stem)
            self.assertEqual(data['report']['total'], 9)
            self.assertNotIn('陈一', str(data))
            self.assertNotIn('topFriends', data['report'])
            second = self.export(personal)
            self.assertEqual(second.name, '2026年个人年报.html')
            self.assertEqual(self.data(second)['report']['total'], 54)
            second.write_bytes(b'keep')
            third = self.export(personal)
            self.assertNotEqual(second, third)
            self.assertEqual(second.read_bytes(), b'keep')
        self.assertEqual(len(list(self.output.iterdir())), 3)

    def test_export_records_follow_actual_file_without_exposing_paths(self):
        report = self.generate()
        self.assertFalse(self.svc.state()['tasks'])
        first, second = self.export(report), self.export(report)
        self.svc.config['export_dir'] = str(self.root/'elsewhere')
        tasks = self.svc.state()['tasks']
        self.assertEqual(len(tasks), 2)
        for task, file in zip(tasks, (second, first)):
            self.assertEqual((task['kind'], task['category'], task['status'], task['progress']),
                             ('export', 'annual', 'completed', 100))
            self.assertEqual((task['title'], task['format']), (file.name, 'html'))
            self.assertFalse({'folder', 'files', 'session', 'incremental'} & task.keys())
            self.assertEqual(self.svc.task_file(task['id']), file)
        self.assertFalse(self.svc.delete_tasks(dict(category='sessions', clear=True))['deleted'])
        self.assertEqual(self.svc.delete_tasks(dict(category='annual', clear=True))['deleted'], 2)
        self.assertTrue(first.is_file() and second.is_file())

    def test_export_history_survives_restart_with_cache_offline(self):
        report = self.generate()
        self.svc.storage_warning = '缓存目录不可用'
        with self.assertRaisesRegex(ValueError, '缓存目录不可用'):
            self.svc._new_job('export', 'queued')
        file = self.export(report)
        task, = self.svc.state()['tasks']
        self.assertNotIn(task['id'], self.svc.events)
        self.svc.shutdown()
        restored = Service(ROOT/'ui', self.root/'state')
        self.addCleanup(restored.shutdown)
        self.assertEqual(restored.task_file(task['id']), file)

    def test_failed_write_does_not_create_a_completed_task(self):
        self.output.write_bytes(b'keep')
        with self.assertRaisesRegex(ValueError, '无法保存年报'):
            self.export(self.generate())
        self.assertFalse(self.svc.state()['tasks'])
        self.assertEqual(self.output.read_bytes(), b'keep')

    def test_html_uses_current_export_palette_even_after_generating_report(self):
        reports = (self.generate(), self.generate('demo_lin'))
        for mode in ('light', 'dark'):
            for i, accent in enumerate(sorted(ACCENT_IDS)):
                with self.subTest(mode=mode, accent=accent):
                    self.svc.settings(dict(theme=mode, accent=accent))
                    text = self.export(reports[i % 2]).read_text(encoding='utf-8')
                    self.assertIn('color-scheme:'+mode+';', text)
                    for key, color in palette(mode, accent).items():
                        self.assertIn('--'+key+':'+color+';', text)
        with patch.object(self.svc.plugins, 'accents', return_value=(('plugin:test','自定义','#123456','#abcdef'),)):
            self.svc.settings(dict(theme='dark', accent='plugin:test'))
            text = self.export(reports[1]).read_text(encoding='utf-8')
            self.assertIn('--primary:#abcdef;', text)

    def test_escaped_names_and_missing_display_name(self):
        self.svc.sessions()
        attack = '</script><img src="https://example.invalid" onerror="alert(1)">'
        self.svc._session_snapshot.names.update({
            'demo_lin': attack, 'demo_chen': 'demo_chen', 'demo_design@chatroom': 'demo_design',
            'demo_books@chatroom': '林间、wxid_private(2人)'})
        file = self.export(self.generate('demo_lin'))
        self.assertEqual(file.parent, self.output)
        self.assertFalse(set('<>:"/\\|?*') & set(file.name))
        pair = self.data(file)
        self.assertEqual(pair['fileStem'], file.stem)
        self.assertEqual(self.export(self.generate('demo_chen')).name, '2026年双人年报 - 会话 1.html')
        self.assertEqual(pair['display'], attack)
        personal = self.data(self.export(self.generate()))
        self.assertIn(attack, [row['name'] for row in personal['report']['topFriends']])
        for value in ('demo_chen', 'demo_design', 'wxid_private'):
            self.assertNotIn(value, str(personal))

    def test_scope_replay_and_injected_paths_or_html_are_rejected(self):
        first = self.generate()
        current = self.generate()
        with self.assertRaises(ValueError):
            self.export(first)
        for bad in (dict(scope='old'), dict(reportId=None), dict(reportId='bogus'), dict(html='<script>'),
                    dict(path='elsewhere.html'), dict(year=2020), dict(report={'text': 'raw'})):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.export(current, **bad)
        self.svc.sessions()
        self.svc.call('set_sessions_hidden', dict(scope=self.scope, hidden=True, sessions=['demo_lin']))
        with self.assertRaises(ValueError):
            self.export(current)
        report = self.generate()
        self.svc._invalidate_connections()
        with self.assertRaises(ValueError):
            self.export(report)
        report = self.generate()
        self.svc.settings(dict(annual_enabled=False))
        self.svc.settings(dict(annual_enabled=True))
        with self.assertRaises(ValueError):
            self.export(report)
        self.assertFalse(self.output.exists())

    def test_invalid_renderer_and_mid_save_switch_leave_no_files(self):
        report = self.generate()
        with patch.object(annual_html, 'render', side_effect=lambda *_: self.svc._invalidate_connections()):
            with self.assertRaises(ValueError):
                self.export(report)
        report = self.generate()
        template = self.assets/'report.js'
        template.write_text('function mountReport(){};</script>', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '模板'):
            self.export(report)
        template.unlink()
        with self.assertRaisesRegex(ValueError, '模板'):
            self.export(report)
        self.assertFalse(self.output.exists())
