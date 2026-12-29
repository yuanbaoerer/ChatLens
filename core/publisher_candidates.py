"""One pending release per listed plugin. A cached row never authorizes a publish."""
import hashlib
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

from . import publisher_upstream as upstream
from .online_protocol import digest, version
from .plugin_catalog import MAX_ZIP, validate_release_tag, validate_repo
from .plugin_registry import CATALOG, REPOSITORY, package_filename, release_tag
from .plugins import verify_files
from .publisher_official import inspect_runtime


def sources(state):
    entries = {e['id']:e for e in state['entries'] if e['id'] not in CATALOG and not e['withdrawn']}
    for entry in state['officials']:
        if entry['id'] in CATALOG and entry['version'] and not entry['withdrawn']:
            entries[entry['id']] = dict(entry, repo=REPOSITORY)
    return entries


def scan(entries, candidates):
    """No ZIP downloads or writes to GitHub/R2 during discovery. Retain results on outages."""
    def probe(entry):
        try:
            return upstream.discover(entry, session), ''
        except (OSError, ValueError) as exc:
            return None, str(exc)[:180]

    errors = []
    if entries:
        with upstream.discovery_session() as session, ThreadPoolExecutor(max_workers=4) as pool:
            for entry, (result, error) in zip(entries, pool.map(probe, entries)):
                key = entry['id']
                if error:
                    errors.append(f"{entry['name']} · {error}")
                elif not result:
                    candidates.pop(key, None)
                else:
                    candidates[key] = dict(base=entry['sha256'], **{k:result[k] for k in
                                           ('tag','version','commit','token','description','author')})
    return errors


def _identity(row):
    return (row['id'], row['repo'].lower(), row['version'], row['commit'])


def merge_reviews(state, issues, candidates):
    # A matching Issue supplies the author's notes. It must not create a second
    # approval path that bypasses the release/asset check.
    entries = sources(state)
    by_source = {_identity(r):r for r in issues if not r['error'] and r['type']=='theme'}
    updates, matched = [], set()
    for key, cached in candidates.items():
        entry = entries.get(key)
        if not entry or not isinstance(cached,dict) or entry['sha256'] != cached.get('base'):
            continue
        try:
            tag = validate_release_tag(cached['tag'])
            if key in CATALOG and tag != release_tag(key, cached['version']):
                continue
            validate_repo(entry['repo'], cached['commit'])
            proof = digest(cached['token'])
            if version(cached['version']) <= version(entry['version']):
                continue
            author, notes = cached['author'], cached['description']
            if not isinstance(author, str) or not isinstance(notes, str):
                continue
        except (KeyError, ValueError, TypeError):
            continue
        item = dict(id=key, repo=entry['repo'], version=cached['version'], commit=cached['commit'])
        source = _identity(item)
        issue = by_source.get(source) if key not in CATALOG else None
        if issue:
            matched.add(source)
            item.update(issue)
            item['description'] += '\n\n' + notes
            proof = hashlib.sha256((proof+issue['token']).encode()).hexdigest()
        else:
            item.update(number='release:'+key, title=entry['name']+' · 版本更新', error='',
                        author=author, description=notes or '请查看发布页的更新说明。',
                        type='runtime' if key in CATALOG else 'theme', license='', permissions='', platforms='')
        item.update(tag=tag, token=proof,
                    releaseUrl=f"https://github.com/{entry['repo']}/releases/tag/{quote(tag, safe='')}")
        updates.append(item)
    return updates + [r for r in issues if _identity(r) not in matched]


def verify_theme_download(entry, release, package, folder):
    """The manual GitHub download must import as the very same two reviewed files."""
    target = Path(folder)/'manual.zip'
    assets = release['assets']
    if len(assets) > 1:
        raise ValueError('该发布页有多个 ZIP，无法确认用户应下载哪一个。请作者保留唯一插件包。')
    if assets:
        upstream.download_asset(entry, assets[0], target, MAX_ZIP)
    else:
        upstream.download_source(entry, release, target, MAX_ZIP)
    try:
        verify_files(target, dict(package, type='theme'), target=Path(folder)/'manual-check')
    except (ValueError, zipfile.BadZipFile, RuntimeError):
        raise ValueError('发布页的 ZIP 与审核源码不一致。请确认仅包含相同的 plugin.json 和 LICENSE。') from None


def prepare_runtime(entry, release, folder):
    key = entry['id']
    if key not in CATALOG or entry['repo'] != REPOSITORY or release['tag'] != release_tag(key, release['version']):
        raise ValueError('插件编号、仓库或发布标签与审核的功能插件不符。')
    name = package_filename(key, release['version'])
    assets = release['assets']
    if len(assets) != 1 or assets[0]['name'] != name or not assets[0]['digest']:
        raise ValueError('请确认插件发布页只包含带 SHA-256 的 '+name+'。')
    path = Path(folder)/name
    upstream.download_asset(entry, assets[0], path, 2**31)
    spec = inspect_runtime(path, release['version'], key)
    if spec['sha256'] != assets[0]['digest']:
        raise ValueError('插件附件与发布页摘要不一致。')
    return path, spec
