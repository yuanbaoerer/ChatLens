"""Publish a reviewed plugin ZIP separately from the main application release."""
import json
import os
import subprocess
import urllib.error
import urllib.request
from http.client import HTTPException
from urllib.parse import quote

from .online_protocol import file_hash
from .plugin_spec import validate_id
from .publisher_cloud import NoRedirect
from .plugin_registry import CATALOG, REPOSITORY, release_tag, release_url

RELEASES = f'/repos/{REPOSITORY}/releases'
CONFLICT = 'GitHub 上同版本的发布页或附件与审核记录不符，已停止发布。'


def _git_token():
    try:
        result = subprocess.run(['git', 'credential', 'fill'], input='protocol=https\nhost=github.com\n\n',
            text=True, capture_output=True, timeout=30, check=True,
            env=dict(os.environ, GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never'),
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        token = next((v[9:] for v in result.stdout.splitlines() if v.startswith('password=')), '')
        if token and token.isascii() and token.isprintable() and not any(c.isspace() for c in token):
            return token
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass
    raise ValueError('无法读取 GitHub 授权，请先在本机 Git 登录仓库所有者账号。')


class _GitHub:
    def __init__(self):
        self.opener = urllib.request.build_opener(NoRedirect())
        self.headers = {'Authorization': 'Bearer ' + _git_token(), 'Accept': 'application/vnd.github+json',
                        'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'MoectPublisher'}
        if self.call('GET', '/user').get('login', '').casefold() != REPOSITORY.split('/')[0].casefold():
            raise ValueError('本机 Git 登录账号与 GitHub 仓库所有者不一致。')

    def call(self, method, path, data=None, *, stream=None, size=None):
        # Never send the publishing token to a URL taken from a submission or API response.
        if stream is None:
            url = 'https://api.github.com' + path
            headers = {'Content-Type': 'application/json'}
            body = json.dumps(data).encode() if data is not None else None
        else:
            url = 'https://uploads.github.com' + path
            headers = {'Content-Type': 'application/zip', 'Content-Length': str(size)}
            body = stream
        request = urllib.request.Request(url, data=body, method=method, headers={**self.headers, **headers})
        try:
            with self.opener.open(request, timeout=300 if stream is not None else 30) as response:
                return json.loads(response.read(8 * 1024 * 1024))
        except urllib.error.HTTPError as error:
            raise ValueError(f'GitHub 插件发布请求失败（HTTP {error.code}），请检查授权和发布页。') from None
        except (OSError, HTTPException, json.JSONDecodeError, UnicodeError):
            raise ValueError('GitHub 插件发布请求未完成，请检查网络后重试。') from None

    def find(self, tag):
        # The by-tag endpoint can omit drafts. Include them for interrupted upload retries.
        page = 1
        while True:
            rows = self.call('GET', RELEASES + f'?per_page=50&page={page}')
            if not isinstance(rows, list):
                raise ValueError(CONFLICT)
            for row in rows:
                if row.get('tag_name') == tag:
                    return row
            if len(rows) < 50:
                return None
            page += 1


def _verify(release, tag, spec):
    assets = release.get('assets', [])
    if release.get('tag_name') != tag or len(assets) != 1:
        raise ValueError(CONFLICT)
    asset = assets[0]
    if (asset.get('name') != spec['filename'] or asset.get('state') != 'uploaded'
            or asset.get('size') != spec['size'] or asset.get('digest') != 'sha256:' + spec['sha256']):
        raise ValueError(CONFLICT)


def publish_plugin(key, spec, path=None, progress=None):
    """Verify the public release, or create it only from a matching approved ZIP."""
    if key not in CATALOG:
        validate_id(key)
    number = spec['version']
    if path is not None and (path.name != spec['filename'] or path.stat().st_size != spec['size']
                             or file_hash(path) != spec['sha256']):
        raise ValueError('插件包与审核时的摘要不同，无法发布至 GitHub。')
    tag = release_tag(key, number)
    if progress:
        progress('正在核对 GitHub 插件发布页')
    api = _GitHub()
    release = api.find(tag)
    if not release or release.get('draft') is True:
        if path is None:
            raise ValueError('GitHub 上缺少此版本的插件发布页，请先恢复审核通过的原版附件。')
        title = f"Moect 插件 · {spec['name']} v{number}"
        info = CATALOG.get(key, {}) | spec
        bounds = info.get('compatibility', {})
        minimum, maximum = bounds.get('minMoect'), bounds.get('maxMoect')
        if minimum and maximum:
            requirement = f'适用于 Moect {minimum} 至 {maximum}。'
        elif minimum:
            requirement = f"需要支持{spec['name']}的 Moect {minimum} 或更高版本。"
        elif maximum:
            requirement = f'支持的最高版本为 Moect {maximum}。'
        else:
            requirement = '请使用带「插件」页面的 Moect。'
        body = (f"{info.get('description', '')}\n\n{requirement}可在「插件」页在线安装，也可以"
                f"下载下方的 `{path.name}` 后，打开「插件 → 本地导入 → 选择 ZIP 压缩包」。\n\n"
                f"SHA-256 `{spec['sha256']}`").strip()
        if not release:
            release = api.call('POST', RELEASES, dict(tag_name=tag, name=title, body=body,
                                                       draft=True, prerelease=False, make_latest='false'))
        rid = release.get('id')
        if (type(rid) is not int or rid < 1 or release.get('draft') is not True or release.get('tag_name') != tag
                or release.get('name') != title or release.get('body', '').replace('\r\n', '\n') != body):
            raise ValueError(CONFLICT)
        endpoint = f'{RELEASES}/{rid}'
        if not release.get('assets'):
            if progress:
                progress('正在上传 GitHub 插件附件')
            with path.open('rb') as stream:
                api.call('POST', endpoint + '/assets?name=' + quote(path.name), stream=stream, size=spec['size'])
            release = api.call('GET', endpoint)
        _verify(release, tag, spec)
        release = api.call('PATCH', endpoint, dict(draft=False, prerelease=False, make_latest='false'))
    _verify(release, tag, spec)
    if release.get('draft') is not False or release.get('prerelease') is not False:
        raise ValueError(CONFLICT)
    return release_url(key, number)
