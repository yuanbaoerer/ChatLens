"""Read-only upstream discovery for the author console. No plugin code is executed."""
import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import Future
from contextlib import contextmanager
from http.client import HTTPException
from urllib.parse import quote, urlsplit

from .online_protocol import digest, version
from .plugin_catalog import MAX_ZIP, validate_release_tag, validate_repo, validate_repo_name
from .plugin_registry import CATALOG, REPOSITORY, parse_release_tag
from .plugin_spec import validate_id, validate_version
from .publisher_cloud import NoRedirect
from .publisher_github import _git_token

_API = 'https://api.github.com/repos/'
_HEADERS = {'User-Agent': 'MoectPublisher', 'Accept-Encoding': 'identity', 'Cache-Control': 'no-cache'}
_INVALID = 'GitHub 发布信息不完整，无法确认插件版本。'
_TAG = '无法从 GitHub 标签唯一确定正式版本，请使用 v1.2.3 或 1.2 等明确的版本号。'
_PAGES, _PAGE_SIZE = 20, 50


class _Session:
    def __init__(self):
        self.opener = urllib.request.build_opener(NoRedirect())
        self._releases = {}
        self._lock = threading.Lock()
        try:
            self.token = _git_token()
        except ValueError:
            self.token = None

    def releases(self, repo, official):
        """Share a single release scan, including its failure, for this check only."""
        request = Future()
        with self._lock:
            shared = self._releases.setdefault((repo.casefold(), official), request)
        if shared is request:
            try:
                request.set_result(_official_releases(self, repo) if official else self.get(repo, '/releases/latest'))
            except Exception as exc:
                request.set_exception(exc)
        return shared.result()

    def get(self, repo, suffix, limit=1024 * 1024):
        headers = dict(_HEADERS, Accept='application/vnd.github+json')
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        request = urllib.request.Request(_API + repo + suffix, headers=headers)
        try:
            with self.opener.open(request, timeout=10) as response:
                raw = response.read(limit + 1)
                if response.status != 200 or len(raw) > limit:
                    raise ValueError(_INVALID)
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and 'Authorization' in headers:
                self.token = None
                return self.get(repo, suffix, limit)
            if exc.code == 404:
                raise ValueError('未找到 GitHub 正式发布、对应标签或仓库，请检查仓库是否公开。') from None
            if exc.code in (403, 429):
                raise ValueError('GitHub 暂时限制了访问，请检查授权或稍后重试。') from None
            raise ValueError(f'GitHub 查询失败（HTTP {exc.code}）。') from None
        except (OSError, HTTPException, json.JSONDecodeError, UnicodeError, RecursionError):
            raise ValueError('无法读取 GitHub 发布信息，请检查网络后重试。') from None


@contextmanager
def discovery_session():
    """Reuse local Git authorization for one scan, never across scans or downloads."""
    session = _Session()
    try:
        yield session
    finally:
        session.token = None


def _number(tag, key, repo):
    # Prefixes must identify a version, this plugin or its repository. Never extract
    # a convenient substring from a date, test build or tag with multiple versions.
    prefix = rf"(?:releases?|stable|version|ver|theme|plugin|moect|{re.escape(key)}|{re.escape(repo.split('/')[1])})"
    match = re.fullmatch(rf'(?:{prefix}[-_./]){{0,3}}(?:v|r|ver|version|release)?'
                         r'([0-9]{1,5})([._-])([0-9]{1,5})(?:\2([0-9]{1,5}))?(?:\+build[._-]?[0-9]+)?',
                         tag, re.I)
    if not match or (match[2] == '-' and len(match[1]) == 4):
        raise ValueError(_TAG)
    return '.'.join(str(int(match[i] or '0')) for i in (1, 3, 4))


def _stable(row):
    if not isinstance(row, dict) or any(type(row.get(k)) is not bool for k in ('draft', 'prerelease')):
        raise ValueError(_INVALID)
    return not row['draft'] and not row['prerelease']


def _official_releases(api, repo):
    latest = {}
    for page in range(1, _PAGES + 1):
        rows = api.get(repo, f'/releases?per_page={_PAGE_SIZE}&page={page}', 8 * 1024 * 1024)
        if not isinstance(rows, list) or len(rows) > _PAGE_SIZE:
            raise ValueError(_INVALID)
        for row in rows:
            tag = parse_release_tag(row.get('tag_name')) if isinstance(row, dict) else None
            if not tag:
                continue
            key, number = tag
            try:
                stable = _stable(row)
            except ValueError:
                # A malformed release must not force a fallback to an older one,
                # nor prevent other plugins in this repository from being checked.
                latest[key] = None
                continue
            if stable and (key not in latest or latest[key] and version(number) > version(latest[key][0])):
                latest[key] = number, row
        if len(rows) < _PAGE_SIZE:
            return latest
    raise ValueError('GitHub 发布记录过多，未能完整核对插件版本。')


def _commit(api, repo, tag):
    ref = api.get(repo, '/git/ref/tags/' + quote(tag, safe=''))
    if not isinstance(ref, dict) or ref.get('ref') != 'refs/tags/' + tag:
        raise ValueError('GitHub 标签与请求不一致。')
    seen = set()
    while isinstance(ref, dict) and isinstance(ref.get('object'), dict):
        obj = ref['object']
        sha = obj.get('sha')
        validate_repo(repo, sha)
        if obj.get('type') == 'commit':
            return sha
        if obj.get('type') != 'tag' or sha in seen or len(seen) >= 8:
            break
        seen.add(sha)
        ref = api.get(repo, '/git/tags/' + sha)
        if not isinstance(ref, dict) or ref.get('sha') != sha:
            break
    raise ValueError('无法将 GitHub 标签解析为唯一的源码提交。')


def _positive(value):
    return type(value) is int and 0 < value <= 2**53 - 1


def _assets(rows):
    if not isinstance(rows, list) or len(rows) > 1000:
        raise ValueError(_INVALID)
    assets = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('name'), str):
            raise ValueError(_INVALID)
        name = row['name']
        if not name.lower().endswith('.zip'):
            continue
        rid, size = row.get('id'), row.get('size')
        if (not _positive(rid) or rid in assets or not _positive(size) or row.get('state') != 'uploaded'
                or not name.isprintable() or len(name) > 255 or re.search(r'[/\\:]', name)):
            raise ValueError('GitHub ZIP 附件尚未上传完成或信息有误。')
        checksum = row.get('digest')
        if checksum not in (None, ''):
            if not isinstance(checksum, str) or not checksum.lower().startswith('sha256:'):
                raise ValueError('GitHub ZIP 附件的 SHA-256 无效。')
            checksum = digest(checksum[7:].lower())
        assets[rid] = dict(id=rid, name=name, size=size, digest=checksum or '')
    return [assets[k] for k in sorted(assets)]


def discover(entry, session=None):
    """Return a review candidate, never an approval or an install instruction."""
    key = entry['id']
    repo = validate_repo_name(entry.get('repo'))
    validate_version(entry.get('version'))
    official = isinstance(key, str) and key in CATALOG
    if official:
        if repo.casefold() != REPOSITORY.casefold():
            raise ValueError(f'功能插件必须来自 {REPOSITORY} 仓库。')
    else:
        validate_id(key)
    api = session or _Session()
    releases = api.releases(repo, official)
    if official:
        if key not in releases:
            return None
        if releases[key] is None:
            raise ValueError(_INVALID)
        number, row = releases[key]
    else:
        row = releases
        if not _stable(row):
            raise ValueError('GitHub 草稿或预发布版本不能用于插件审核。')
        number = _number(validate_release_tag(row.get('tag_name')), key, repo)
    if version(number) <= version(entry['version']):
        return None
    tag = validate_release_tag(row['tag_name'])
    rid, text, user = row.get('id'), row.get('body') or '', row.get('author') or {}
    author = user.get('login', '') if isinstance(user, dict) else None
    if (not _positive(rid) or not isinstance(text, str) or not isinstance(author, str)
            or not author.isprintable() or len(author) > 100):
        raise ValueError(_INVALID)
    candidate = dict(tag=tag, version=number, commit=_commit(api, repo, tag), releaseId=rid,
                     url=f"https://github.com/{repo}/releases/tag/{quote(tag, safe='')}",
                     description=text, author=author, assets=_assets(row.get('assets')))
    source = {k: entry.get(k) for k in ('id', 'repo', 'name', 'version', 'commit')}
    proof = [source, candidate, row.get('name'), user.get('id')]
    candidate['token'] = hashlib.sha256(json.dumps(proof, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    if len(text) > 4000:
        candidate['description'] = text[:4000] + '…（完整内容见发布页）'
    return candidate


class _AssetRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        if (urlsplit(req.full_url).netloc != 'api.github.com' or url.scheme != 'https' or url.netloc not in
                ('release-assets.githubusercontent.com', 'objects.githubusercontent.com', 'github-releases.githubusercontent.com')):
            raise ValueError('GitHub 附件跳转到非预期地址，已停止下载。')
        return urllib.request.Request(newurl, headers=_HEADERS)


def _download(url, destination, limit, size=None, checksum=''):
    if not _positive(limit) or size is not None and (not _positive(size) or size > limit):
        raise ValueError('插件 ZIP 大小超出允许范围。')
    if checksum:
        digest(checksum)
    request = urllib.request.Request(url, headers=dict(_HEADERS, Accept='application/octet-stream'))
    opener = urllib.request.build_opener(_AssetRedirect() if size else NoRedirect())
    deadline = time.monotonic() + (300 if limit > MAX_ZIP else 30)
    created = False
    try:
        with opener.open(request, timeout=15) as response:
            length = response.headers.get('Content-Length')
            if (response.status != 200 or response.headers.get('Content-Encoding', 'identity') != 'identity'
                    or length is not None and (not length.isdigit() or not 0 < int(length) <= limit
                                                or size is not None and int(length) != size)):
                raise ValueError('GitHub 附件长度不符或超出允许范围。')
            expected = size or (int(length) if length is not None else limit)
            sha, total = hashlib.sha256(), 0
            with destination.open('xb') as out:
                created = True
                while block := response.read1(min(256 * 1024, expected - total + 1)):
                    total += len(block)
                    if total > expected or time.monotonic() > deadline:
                        raise ValueError('GitHub 附件下载超时或超出允许范围。')
                    sha.update(block)
                    out.write(block)
            if not total or ((size or length) and total != expected) or (checksum and sha.hexdigest() != checksum):
                raise ValueError('GitHub 插件附件不完整或 SHA-256 不一致。')
        created = False
        return sha.hexdigest()
    except (OSError, HTTPException):
        raise ValueError('未能下载 GitHub 公开插件文件，请检查网络、发布页和保存路径。') from None
    finally:
        if created:
            destination.unlink(missing_ok=True)


def download_asset(entry, asset, destination, limit):
    repo = validate_repo_name(entry.get('repo'))
    if (not _positive(asset.get('id')) or not _positive(asset.get('size'))
            or not isinstance(asset.get('name'), str) or not asset['name'].lower().endswith('.zip')):
        raise ValueError('GitHub ZIP 附件编号、大小或名称无效。')
    return _download(_API + repo + '/releases/assets/' + str(asset['id']), destination, limit,
                     asset['size'], asset.get('digest', ''))


def download_source(entry, release, destination, limit):
    repo, sha = entry.get('repo'), release.get('commit')
    validate_repo(repo, sha)
    return _download(f'https://codeload.github.com/{repo}/zip/{sha}', destination, min(MAX_ZIP, limit))
