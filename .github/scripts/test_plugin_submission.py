"""Synthetic checks only. No network, credentials, or uploaded code."""
import json
import re
import unittest
from pathlib import Path
from unittest.mock import Mock

from check_plugin_submission import CONSENT, FIELDS, check
from core.plugin_spec import MAX_LICENSE, MAX_THEME, validate_theme


class SubmissionTests(unittest.TestCase):
    def setUp(self):
        self.theme = dict(id='ocean-blue', name='海洋蓝', type='theme', version='1.0.0',
                          description='海洋蓝明暗两套配色', light='#226395', dark='#99caff')
        self.body = dict(zip(FIELDS, ('配色主题', 'ocean-blue', '1.0.0', 'https://github.com/example/colors',
                                     'a'*40, 'MIT', 'Windows, macOS, Linux', '提供明暗两套配色', '无', '- [x] '+CONSENT)))
        self.read = Mock(side_effect=[json.dumps(self.theme).encode(), b'MIT'])

    def submit(self, **changes):
        fields = self.body | changes
        body = '\r\n\r\n'.join(f'### {label}\r\n\r\n{value}' for label, value in fields.items())
        return check(body, self.read)

    def test_form(self):
        text = (Path(__file__).resolve().parents[1]/'ISSUE_TEMPLATE/plugin.yml').read_text(encoding='utf-8')
        self.assertEqual(tuple(re.findall(r'^      label: (.+)$', text, re.M)), FIELDS)
        self.assertIn('- label: ' + CONSENT, text)
        self.assertIn('        - 功能类型\n', text)
        self.assertIn('通过', self.submit())
        prefix = 'example/colors/' + 'a'*40 + '/'
        self.assertEqual([call.args for call in self.read.mock_calls],
                         [(prefix+'plugin.json', MAX_THEME), (prefix+'LICENSE', MAX_LICENSE)])

    def test_other_requires_review(self):
        for kind in ('功能类型', '其他类型（需接口评审）'):
            self.assertIn('人工评审', self.submit(插件类型=kind, 数据访问与联网='读取选定音频'))
            with self.assertRaisesRegex(ValueError, '三个系统'):
                self.submit(插件类型=kind, 兼容系统='Linux', 数据访问与联网='读取选定音频')
        self.read.assert_not_called()

    def test_reject_before_fetch(self):
        for field, value in [('兼容系统', 'Windows, macOS'), ('插件 ID', 'con'), ('插件 ID', 'sensevoice'), ('插件 ID', '../x'),
                             ('源码仓库', 'https://github.com/x/..'), ('源码仓库', 'https://github.com@host/x/y'),
                             ('提交 SHA', 'main'), ('版本号', '01.0.0'), ('数据访问与联网', '需要联网'),
                             ('功能说明', '描述\n### 版本号\n伪造字段'), ('投稿确认', '- [ ] ' + CONSENT)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.submit(**{field: value})
        self.read.assert_not_called()

    def test_reject_theme(self):
        for field, value in [('id', 'blue'), ('type', 'python'), ('name', '\u202e伪装'), ('description', '含\n换行符号'),
                             ('light', '#FFFFFF'), ('dark', '#202020'), ('script', 'anything')]:
            raw = json.dumps(self.theme | {field: value}).encode()
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_theme(raw)
        with self.assertRaises(ValueError):
            self.submit(版本号='1.0.1')

    def test_reject_invalid_license(self):
        self.read.side_effect = [json.dumps(self.theme).encode(), b'\x00']
        with self.assertRaises(ValueError):
            self.submit()


if __name__ == '__main__':
    unittest.main()
