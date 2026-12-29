"""Offline coverage for the anonymous submission reader and review snapshot."""
import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from core import plugin_submissions as inbox


class Reply(io.BytesIO):
    status = 200

    def __init__(self, data):
        super().__init__(json.dumps(data).encode())


class SubmissionInboxTests(unittest.TestCase):
    def setUp(self):
        self.opener = self.enterContext(patch.object(inbox, 'build_opener'))
        self.request = self.opener.return_value.open
        values = ['配色主题', 'sea-mist', '1.0.0', 'https://github.com/sample/sea-mist', 'A'*40, 'MIT',
                  'Windows, macOS, Linux', '为浅色和深色提供主题', '无', '- [x] ' + inbox.CONSENT]
        body = '\r\n\r\n'.join(f'### {k}\r\n\r\n{v}' for k, v in zip(inbox.FIELDS, values))
        self.issue = dict(number=76, title='[插件] 海雾', body=body, state='open', user={'login':'sample'},
                          updated_at='2026-12-24T00:00:00Z', html_url='https://wrong.invalid/')

    def test_list_filter_and_pagination(self):
        unrelated = dict(number=3, state='open', title='功能建议', body='普通功能')
        page = [self.issue, dict(self.issue, number=77, pull_request={}), dict(self.issue, number=78, state='closed')]
        malformed = dict(self.issue, number=79, body='字段不足')
        self.request.side_effect = [Reply(page+[unrelated]*(inbox.PAGE_SIZE-len(page))),
                                    Reply([malformed, self.issue, dict(self.issue, title='无前缀', number=80)])]
        reviews = inbox.list_submissions()
        self.assertEqual([row['number'] for row in reviews], [76, 79, 80])
        self.assertEqual(reviews[0]['url'], 'https://github.com/mofan6/Moect/issues/76')
        self.assertEqual(reviews[0]['commit'], 'a'*40)
        self.assertEqual(reviews[0]['repo'], 'sample/sea-mist')
        self.assertTrue(reviews[1]['error'])
        self.assertFalse(reviews[1]['repo'])
        for page_no, call in enumerate(self.request.call_args_list, 1):
            req = call.args[0]
            self.assertTrue(req.full_url.startswith(inbox.API+'?state=open'))
            self.assertTrue(req.full_url.endswith(f'&page={page_no}'))
            self.assertEqual(req.get_method(), 'GET')
            self.assertFalse(req.has_header('Authorization'))
            self.assertFalse(req.has_header('Cookie'))
        self.opener.assert_called_with(inbox._NoRedirect)

    def test_manual_lookup_is_bounded_and_open_only(self):
        for invalid in (None, True, -1, 0, 1.0, '76', '../../other', 2**40):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                inbox.get_submission(invalid)
        self.request.assert_not_called()
        for change in ({'number':88}, {'pull_request':{}}, {'state':'closed'}, {'title':'需求', 'body':'无关'}):
            self.request.return_value = Reply(self.issue | change)
            with self.assertRaises(ValueError):
                inbox.get_submission(76)
        self.request.return_value = Reply(self.issue)
        self.assertEqual(inbox.get_submission(76)['type'], 'theme')
        self.assertEqual(self.request.call_args.args[0].full_url, inbox.API+'/76')

    def test_token_covers_untrimmed_text_and_metadata(self):
        issue = self.issue.copy()
        issue['body'] = issue['body'].replace('为浅色和深色提供主题', '\u202e' + '长'*4200)
        review = inbox._review(issue)
        self.assertNotIn('\u202e', review['description'])
        self.assertLess(len(review['description']), 3050)
        edits = [{'body':issue['body'].replace('长'*4200,'长'*4201)}, {'title':'[插件] 更名'},
                 {'user':{'login':'another'}}, {'number':102}, {'updated_at':'2026-12-25'}]
        for change in edits:
            self.assertNotEqual(review['token'], inbox._review(issue | change)['token'])

    def test_network_errors_and_size_limits(self):
        for code, hint in ((404, '未找到'), (403, '限制'), (429, '限制'), (502, '不可用')):
            self.request.side_effect = HTTPError(inbox.API, code, 'test', {}, None)
            with self.assertRaisesRegex(ValueError, hint):
                inbox.get_submission(76)
        self.request.side_effect = None
        self.request.return_value = Reply('x'*524288)
        with self.assertRaisesRegex(ValueError, '数据异常'):
            inbox.get_submission(76)
        with self.assertRaisesRegex(ValueError, '重定向'):
            inbox._NoRedirect().redirect_request()
