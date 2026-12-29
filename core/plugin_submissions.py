"""Shared Issue Form parser and anonymous, read-only intake for the author console."""
import hashlib
import json
import re
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .plugin_spec import validate_id, validate_version

API = 'https://api.github.com/repos/mofan6/Moect/issues'
ISSUES = 'https://github.com/mofan6/Moect/issues/'
PAGE_SIZE = 50
MAX_PAGES = 4
FIELDS = ('插件类型', '插件 ID', '版本号', '源码仓库', '提交 SHA', '许可证', '兼容系统', '功能说明', '数据访问与联网', '投稿确认')
CONSENT = '我有权提交此版本并允许按上述许可证分发，投稿内容已脱敏。'
PLATFORMS = {'Windows', 'macOS', 'Linux'}
REPO = re.compile(r'https://github\.com/([a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_.-]{1,100})/?')


def parse_submission(body):
    parts = re.split(r'^### (.+)$', body.replace('\r\n', '\n').strip(), flags=re.M)
    if parts[0] or tuple(parts[1::2]) != FIELDS:
        raise ValueError('请使用插件投稿表单，保留原有的三级标题和顺序，正文中不要再添加三级标题。')
    values = [part.strip() for part in parts[2::2]]
    if any(not value or value == '_No response_' for value in values):
        raise ValueError('请完整填写投稿表单。')
    kind, key, number, repo, sha, license_name, systems, features, access, consent = values
    validate_id(key)
    validate_version(number)
    match = REPO.fullmatch(repo)
    if not match or match[1].split('/')[0].endswith('-') or match[1].split('/')[1] in ('.', '..') or repo.rstrip('/').endswith('.git'):
        raise ValueError('请填写仓库首页地址，格式为 https://github.com/owner/repo。')
    if not re.fullmatch('[0-9a-fA-F]{40}', sha):
        raise ValueError('请复制完整的 40 位提交 SHA。')
    if len(license_name) > 100 or not license_name.isprintable():
        raise ValueError('请填写许可证名称，最多 100 个字符。')
    platforms = {s.strip() for s in systems.split(',')}
    if platforms != PLATFORMS:
        raise ValueError('所有插件都须兼容 Windows、macOS 和 Linux，请验证后勾选全部三个系统。')
    if len(features) < 5:
        raise ValueError('请详细说明插件用途和使用方式。')
    if consent not in ('- [x] ' + CONSENT, '- [X] ' + CONSENT):
        raise ValueError('请确认有权分发并已脱敏。')
    if kind not in ('功能类型', '其他类型（需接口评审）') and (kind != '配色主题' or access != '无'):
        raise ValueError('配色主题的数据访问与联网请填“无”。其他能力请选择「功能类型」。')
    return dict(type='theme' if kind == '配色主题' else 'other', id=key, version=number,
                repo=match[1], commit=sha.lower(), license=license_name,
                platforms='Windows, macOS, Linux',
                description=features, permissions=access)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('GitHub 接口发生重定向，请检查仓库地址。')


def _request(suffix, limit):
    request = Request(API + suffix, headers={'Accept': 'application/vnd.github+json',
                      'User-Agent': 'MoectPublisher', 'Cache-Control': 'no-cache', 'Accept-Encoding': 'identity'})
    try:
        with build_opener(_NoRedirect).open(request, timeout=8) as response:
            data = response.read(limit+1)
            if response.status != 200 or len(data) > limit:
                raise ValueError('GitHub 返回的数据异常，请尝试按编号导入。')
        return json.loads(data)
    except HTTPError as exc:
        if exc.code == 404:
            raise ValueError('未找到该投稿，请核对 Issue 编号。') from None
        if exc.code in (403, 429):
            raise ValueError('GitHub 暂时限制了请求，请稍后再试。') from None
        raise ValueError('GitHub 暂时不可用，请稍后重试。') from None
    except (OSError, HTTPException, json.JSONDecodeError, UnicodeError, RecursionError):
        raise ValueError('无法读取 GitHub 投稿，请检查网络后重试。') from None


def _display(value, limit):
    text = ''.join(c if c.isprintable() or c == '\n' else ' ' for c in value[:limit])
    return text if len(value) <= limit else text + '…（完整内容见原投稿）'


def _valid_number(number):
    return type(number) is int and 0 < number <= 2_147_483_647


def _review(issue):
    if not isinstance(issue, dict) or issue.get('state') != 'open' or 'pull_request' in issue:
        return None
    number, title, body = issue.get('number'), issue.get('title'), issue.get('body') or ''
    if not (_valid_number(number) and isinstance(title, str) and isinstance(body, str)):
        return None
    if not title.startswith('[插件]') and not ('### 插件 ID' in body and '### 提交 SHA' in body):
        return None
    user = issue.get('user') or {}
    author = user.get('login') if isinstance(user, dict) else None
    if not isinstance(author, str):
        author = '未知作者'
    # Bind decisions to the full submission, including content outside the preview.
    identity = [number, issue.get('id'), title, author, issue.get('updated_at'), issue['state'], body]
    token = hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()
    try:
        fields = parse_submission(body)
        fields['description'] = _display(fields['description'], 3000)
        fields['permissions'] = _display(fields['permissions'], 1200)
        error = ''
    except ValueError as exc:
        fields = dict(type='other', id='', version='', repo='', commit='', license='',
                      platforms='', description='', permissions='')
        error = str(exc)
    return dict(number=number, title=_display(title, 180), author=_display(author, 80),
                url=ISSUES + str(number), token=token, status='pending', error=error, **fields)


def list_submissions():
    """Read at most 200 recently updated open items. Older ones can be fetched by number."""
    reviews = {}
    for page in range(1, MAX_PAGES+1):
        items = _request(f'?state=open&sort=updated&direction=desc&per_page={PAGE_SIZE}&page={page}', 8*1024*1024)
        if not isinstance(items, list) or len(items) > PAGE_SIZE:
            raise ValueError('GitHub 投稿列表格式异常，请稍后重试。')
        for issue in items:
            review = _review(issue)
            if review:
                reviews.setdefault(review['number'], review)
        if len(items) < PAGE_SIZE:
            break
    return list(reviews.values())


def get_submission(number):
    if not _valid_number(number):
        raise ValueError('请输入有效的 Issue 编号。')
    review = _review(_request(f'/{number}', 512*1024))
    if not review or review['number'] != number:
        raise ValueError('该编号不是开放中的插件投稿，请检查 Issue 类型和状态。')
    return review
