"""Read Issue Form data and bounded files from a public commit. Never run contributor code."""
import json
import os
import sys
from http.client import HTTPException
from pathlib import Path
from urllib.request import HTTPRedirectHandler, build_opener

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core.plugin_spec import MAX_LICENSE, MAX_THEME, validate_license, validate_theme
from core.plugin_submissions import CONSENT, FIELDS, parse_submission


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('读取文件时发生重定向，请填写仓库的当前地址。')


def fetch(path, limit):
    try:
        url = 'https://raw.githubusercontent.com/' + path
        with build_opener(NoRedirect).open(url, timeout=10) as response:
            return response.read(limit + 1)
    except (OSError, HTTPException):
        raise ValueError('请检查仓库是否公开、提交 SHA 是否正确，以及该提交根目录下是否有 plugin.json 和 LICENSE。') from None


def check(body, read=fetch):
    review = parse_submission(body)
    if review['type'] == 'other':
        return '表单字段检查通过，所需接口和数据权限待人工评审。'
    prefix = f"{review['repo']}/{review['commit']}/"
    theme = validate_theme(read(prefix + 'plugin.json', MAX_THEME))
    if (theme['id'], theme['version']) != (review['id'], review['version']):
        raise ValueError('插件 ID 或版本号与该提交的 plugin.json 不一致。')
    validate_license(read(prefix + 'LICENSE', MAX_LICENSE))
    return '表单、主题配置和许可证文件格式检查通过，仍需人工审核源码及分发许可。'


def self_test():
    from test_plugin_submission import SubmissionTests
    import unittest
    result = unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(SubmissionTests))
    if not result.wasSuccessful():
        raise ValueError('投稿自测未通过，请查看工作流日志。')
    return '模拟投稿检查通过。'


def main():
    try:
        if os.environ['GITHUB_EVENT_NAME'] in ('workflow_dispatch', 'push'):
            message = self_test()
        else:
            event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text(encoding='utf-8'))
            message = check(event['issue']['body'] or '')
        code = 0
    except ValueError as error:
        message = f'检查未通过。{error} 修改原 Issue 后将重新检查。'
        code = 1
    print(message)
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as out:
        out.write('### 插件投稿检查\n\n' + message + '\n')
    return code


if __name__ == '__main__':
    raise SystemExit(main())
