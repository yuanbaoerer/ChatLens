"""Extend conversation archives without re-exporting existing attachments."""

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import uuid
from collections import Counter
from contextlib import ExitStack, closing, suppress
from pathlib import Path
from urllib.parse import quote

from . import incremental_json as documents
from .export_options import export_preferences, is_system_message
from .incremental_source import SourceCheck, valid_time
from .incremental_media import may_have_gaps, watch_history
from .resources import BatchMediaIndex, ResourceStore
from .paths import is_link, is_link_stat
from .version import APP_NAME

MARK = b'\n<!-- Moect-HTML-1 '
GROUP = re.compile(r'update-[0-9a-f]{32}')
DAMAGED = '归档文件已改动或不完整，请选择原始归档，或另行完整导出。'
STALE = '归档或聊天快照已变化，请重新核对后再更新。'


def owner(library):
    identity = library.get('wxid') or (library.get('profile') or {}).get('wxid')
    if not identity and library.get('finder_account'):
        identity = 'iphone:' + library['finder_account']
    if not identity or library.get('demo'):
        return None
    return hashlib.sha256(('moect/account/' + identity).encode()).hexdigest()


def eligible(options, packaging):
    return (not packaging.get('zip') and not options.get('demo')
            and options.get('format') in ('html', *documents.FORMATS) and options.get('kind', 'all') == 'all'
            and not options.get('query', '').strip())


def locate(folder):
    """Accept the viewer folder or the enclosing single-session export folder."""
    folder = Path(folder)
    if is_link(folder) or not folder.is_dir():
        raise ValueError('原归档已移动，请重新选择归档文件夹。')
    folder = folder.resolve()
    entry = folder/'index.html'
    if not entry.is_file() or is_link(entry):
        raise ValueError('请选择 HTML、JSON 或 JSONL 会话或批量归档文件夹。')
    # Only follow a redirect emitted by export_index to an immediate child.
    # Long escaped titles can push the redirect beyond the first 8 KiB.
    header = index_bytes(entry)
    redirect = re.search(rb'<script>location\.replace\("([^/"]+)/index\.html"\);</script>', header)
    if not redirect:
        return entry
    for part in folder.iterdir():
        if quote(part.name).encode() == redirect[1] and not is_link(part) and part.is_dir():
            return part/'index.html'
    raise ValueError(DAMAGED)


def index_bytes(path):
    if is_link(path) or path.resolve() != path or not path.is_file() or path.stat().st_size > 64 * 1024**2:
        raise ValueError(DAMAGED)
    return path.read_bytes()


def checked_index(row):
    if row.get('digest'):
        if _stamp(row['path']) != row['file_stamp']:
            raise ValueError(STALE)
        return
    raw = index_bytes(row['path'])
    if hashlib.sha256(raw).digest() != row['checksum']:
        raise ValueError(STALE)
    return raw


def read_index(raw):
    page, marker, tail = raw.rpartition(MARK)
    if not marker:
        page = raw
    elif tail != hashlib.sha256(page).hexdigest().encode() + b' -->':
        raise ValueError(DAMAGED)
    if b'const manifest=' not in page:
        raise ValueError('请选择 Moect 导出的 HTML、JSON 或 JSONL 会话归档文件夹。')
    try:
        manifest = json.JSONDecoder().raw_decode(page.split(b'const manifest=', 1)[1].decode('utf8'))[0]
    except (ValueError, RecursionError):
        raise ValueError(DAMAGED) from None
    return validate(manifest, bool(marker), 'html')


def validate(manifest, marker, fmt):
    try:
        if (manifest['application'] != APP_NAME or not isinstance(manifest['session'], str)
                or not isinstance(manifest['filters'].get('query',''), str)
                or not isinstance(manifest['resource_summary'], dict) or 'theme' not in manifest
                or any(type(n) is not int or n < 0 for n in manifest['resource_summary'].values())
                or not isinstance(manifest['name'], str) or not isinstance(manifest['exported_at'], str)
                or export_preferences(manifest['export_options']) != manifest['export_options']
                or type(manifest['count']) is not int or manifest['count'] < 0
                or any(not valid_time(v) for k,v in manifest['filters'].items() if k in ('start','end'))
                or bool(marker) != ('incremental' in manifest)):
            raise ValueError(DAMAGED)
        groups = {'': None}
        if marker:
            info = manifest['incremental']
            groups = info['groups']
            if (not isinstance(info['source'], dict) or not isinstance(info['owner'], str)
                    or not isinstance(groups, dict) or '' not in groups
                    or any(k and not GROUP.fullmatch(k) for k in groups)):
                raise ValueError(DAMAGED)
        if fmt == 'html':
            if (not isinstance(manifest['chunks'], list)
                    or sum(c['count'] for c in manifest['chunks']) != manifest['count']):
                raise ValueError(DAMAGED)
        elif ('chunks' in manifest or any(t is not None and not valid_time(t)
                                         for t in (manifest['start_time'], manifest['end_time']))):
            raise ValueError(DAMAGED)
        files = set()
        for chunk in manifest.get('chunks', ()):
            group, slash, name = chunk['file'].rpartition('/')
            if (group not in groups or bool(group) != bool(slash) or not re.fullmatch(r'c[0-9]{6,}\.js', name)
                    or chunk['file'] in files or type(chunk.get('gaps', False)) is not bool
                    or type(chunk['count']) is not int or not 0 < chunk['count'] <= 500):
                raise ValueError(DAMAGED)
            files.add(chunk['file'])
    except (TypeError, KeyError, AttributeError, ValueError, IndexError, RecursionError):
        raise ValueError(DAMAGED) from None
    if manifest.get('partial'):
        raise ValueError('这份归档来自不完整的快照，请用完整快照重新导出后再增量更新。')
    if not eligible(dict(manifest['filters'], format=fmt, demo=manifest.get('demo', True)), {}):
        raise ValueError('演示归档、按关键词或消息类型筛选的归档不支持增量更新。')
    return manifest


def _files(folder, cancel, base=''):
    """Walk only immutable data. Uncommitted generations cannot affect the active view."""
    if is_link(folder) or (not base and not os.path.isdir(folder)):
        raise ValueError(DAMAGED)
    with os.scandir(folder) as items:
        for item in sorted(items, key=lambda f: f.name):
            cancel()
            name = item.name
            if name.startswith('.') or name in ('Thumbs.db', 'desktop.ini'):
                continue
            if not base and (name == 'index.html' or GROUP.fullmatch(name)):
                continue
            info = item.stat(follow_symlinks=False)
            if is_link_stat(info):
                raise ValueError(DAMAGED)
            if stat.S_ISDIR(info.st_mode):
                yield from _files(item.path, cancel, base + name + '/')
            elif stat.S_ISREG(info.st_mode):
                yield base + name, item.path, info
            else:
                raise ValueError(DAMAGED)


def fingerprint(folder, cancel, *, content=True, filenames=None):
    data, stamp = hashlib.sha256(), hashlib.sha256()
    for name, path, info in _files(folder, cancel):
        key = name.encode() + b'\0' + info.st_size.to_bytes(8, 'big')
        stamp.update(key)
        stamp.update(str((info.st_mtime_ns, info.st_ctime_ns, info.st_ino)).encode())
        if filenames is not None:
            filenames.add(name)
        # Even when media metadata matches, verify the actual message bytes.
        chunk = name.endswith('.js') and '/' not in name
        if content:
            data.update(key)
        if content or chunk:
            with open(path, 'rb') as stream:
                while block := stream.read(1024**2):
                    cancel()
                    if content:
                        data.update(block)
                    if chunk:
                        stamp.update(block)
    return data.hexdigest(), stamp.hexdigest()


def assets(path):
    return path.parent if path.name == 'index.html' else path.parent/(path.stem + '_assets')


def _stamp(path):
    if is_link(path) or path.resolve() != path or not path.is_file():
        raise ValueError(DAMAGED)
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino


def verify(path, groups, cancel, content=True):
    stamps = {}
    for group, checksum in groups.items():
        data, stamps[group] = fingerprint(assets(path)/group, cancel, content=content)
        if checksum != (data if content else stamps[group]):
            raise ValueError(DAMAGED if content else STALE)
    return stamps


def recheck(plan, cancel):
    # Check the original generations of every child, including the unselected side.
    for row in plan['rows']:
        verify(row['path'], row['stamps'], cancel, False)
        if row.get('digest'):
            checked_index(row)
            if documents.digest(row['path'], cancel) != row['digest']:
                raise ValueError(STALE)


class ArchiveUpdate:
    def __init__(self, account, previous=None, direction='both', before=0, *, row=None, progress=None):
        self.previous = previous or {}
        self.repairs = row['repairs'] if row else None
        self.path = row['path'] if row else None
        self.progress = progress
        self.account = account
        self.info = self.previous.get('incremental', {})
        self.before = before if direction in ('before', 'both') else 0
        self.source = SourceCheck.from_manifest(previous, direction) if previous else SourceCheck()
        self.group = 'update-' + uuid.uuid4().hex if previous else ''
        self.prefix = self.group + '/' if self.group else ''
        self.patches = {}
        if self.path and self.path.suffix != '.html':
            self.prefix = assets(self.path).name + '/' + self.prefix

    def _checkpoint(self, out, cancel):
        groups = dict(self.info.get('groups', {}))
        stamps = dict(self.info.get('stamps', {}))
        groups[self.group], stamps[self.group] = fingerprint(out, cancel)
        return dict(owner=self.account, source=self.source.checkpoint(), groups=groups, stamps=stamps, nested_gaps=True)

    def finish_document(self, out, result, cancel):
        from .exporting import time_span
        first, last = time_span((self.previous, result))
        summary = Counter(self.previous.get('resource_summary', {}))
        summary.update(result['resource_summary'])
        self.manifest = dict(self.document, resource_summary=dict(summary),
                             start_time=first, end_time=last, incremental=self._checkpoint(out, cancel))

    def finish(self, out, template, manifest, faces, cancel):
        # Only a new generation's assets are written, never a file used by the old page.
        if self.previous:
            for chunk in manifest['chunks']:
                chunk['file'] = self.prefix + chunk['file']
            chunks = manifest['chunks']
            # Use the exact split written by write_html_chunks, even for rows without a valid time.
            split, remaining = 0, self.before
            while remaining > 0 and split < len(chunks):
                remaining -= chunks[split]['count']
                split += 1
            if remaining:
                raise ValueError(STALE)
            chunks[split:split] = self.previous['chunks']
            # The checkpoint includes filtered and duplicate rows, even with no visible backfill.
            if self.source.first_time is not None:
                manifest['filters']['start'] = self.source.first_time
            manifest['count'] += self.previous['count']
            summary = Counter(self.previous['resource_summary'])
            summary.update(manifest['resource_summary'])
            manifest['resource_summary'] = dict(summary)
            faces = self.info['faces'] | {name:self.prefix + path for name, path in faces.items()}
        reports = list(self.previous.get('reports', ()))
        report = out/'resource-report.jsonl'
        if report.is_file() and report.stat().st_size:
            reports.append([manifest['exported_at'], self.prefix + report.name])
        manifest['reports'] = reports
        manifest['incremental'] = dict(self._checkpoint(out, cancel), faces=faces)
        config = json.dumps(manifest, ensure_ascii=False).replace('<', '\\u003c')
        page = template.replace('__MANIFEST__', config).encode('utf8')
        with (out/'index.html').open('xb') as entry:
            entry.write(page + MARK + hashlib.sha256(page).hexdigest().encode() + b' -->')
            entry.flush()
            os.fsync(entry.fileno())
        self.manifest = manifest


def inspect_session(path, raw, account, archive, cancel, batch_media=None, document=None):
    if document:
        count, saved = document
        stamp = _stamp(path)
        manifest = validate(documents.read_view(path, count, saved, cancel), saved is not None, path.suffix[1:])
    else:
        manifest = read_index(raw)
    username = manifest['session']
    legacy = 'incremental' not in manifest
    if not account or (not legacy and account != manifest['incremental']['owner']):
        raise ValueError('当前连接的账号与归档不一致，请先连接原账号。')
    if not archive.has_session(username):
        raise ValueError('当前快照中找不到这个会话，请先刷新快照。')
    if legacy:
        from .incremental_legacy import upgrade
        filenames = set()
        digest, asset_stamp = fingerprint(assets(path), cancel, filenames=filenames)
        if document:
            filenames = {assets(path).name + '/' + name for name in filenames}
        checkpoint = upgrade(path, manifest, archive, cancel, filenames)
        manifest['incremental'] = dict(owner=account, source=checkpoint, groups={'':digest})
        if (path.parent/'resource-report.jsonl').is_file():
            manifest['reports'] = [[manifest['exported_at'], 'resource-report.jsonl']]
        stamps = {'':asset_stamp}
    info = manifest['incremental']
    source = SourceCheck.from_manifest(manifest)
    # Unfiltered previews only need new row counts, not rendered text or attachment metadata.
    include_system = manifest['export_options']['include_system_messages']
    messages = (source.pending(archive._raw(username, start=source.start), cancel, archive, username)
                if include_system else archive.messages(username, cancel=cancel, for_export=True, source_check=source))
    repairs = {}
    with ExitStack() as stack, closing(messages):
        if may_have_gaps(manifest):
            store = stack.enter_context(closing(ResourceStore(archive.data, username, path.parent, cancel,
                options=manifest['export_options'], remote_media=False, batch_media=batch_media, probe=True)))
            repairs = stack.enter_context(watch_history(source, path, manifest, store))
        counts = Counter(source.is_before for msg in messages if include_system or not is_system_message(msg))
    before, after = counts[True], counts[False]
    row = dict(path=path, manifest=manifest, before=before, after=after, both=before+after, repairs=repairs)
    if document:
        row.update(digest=manifest['digest'], file_stamp=stamp)
    else:
        row['checksum'] = hashlib.sha256(raw).digest()
    if not legacy:
        if not row['both'] and not repairs and info.get('stamps'):
            # A moved archive may have different file metadata but identical content.
            stamps = {g: fingerprint(assets(path)/g, cancel, content=False)[1] for g in info['groups']}
            if stamps == info['stamps']:
                return dict(row, stamps=stamps)
        stamps = verify(path, info['groups'], cancel)
    info['stamps'] = row['stamps'] = stamps
    if not row['both'] and not repairs:
        return row
    if not document and not isinstance(info.get('faces'), dict):
        # Older viewers used the latest generation's script for their entire face catalog.
        group = next(reversed(info['groups']))
        faces = path.parent/group/'builtin-faces.js'
        if is_link(faces) or not faces.is_file() or faces.stat().st_size > 256*1024:
            raise ValueError(DAMAGED)
        try:
            data = faces.read_text('utf8').split('window.MoectInlineFaces=', 1)[1]
            mapping = json.JSONDecoder().raw_decode(data)[0]
            info['faces'] = {name:(Path(group)/file).as_posix() for name,file in mapping.items()}
        except (IndexError, AttributeError, TypeError, ValueError):
            raise ValueError(DAMAGED) from None
    row.update(legacy=legacy, source=source)
    return row


# Match only the immediate child links written by export_index. Never follow a supplied URL.
LINK = re.compile(r'(<li><a href="([^/"]+)/index\.html">[^<]*</a><span>)[0-9]+( 条(?: · HTML)?</span></li>)'.encode())


def inspect(path, library, archive, cancel):
    raw = index_bytes(path)
    account = owner(library)
    batch = '<title>聊天记录归档</title>'.encode() in raw and b'<li><a href="' in raw
    docs = {}
    if batch and (documents.MARK in raw or documents.LINK.search(raw)):
        entries, batch = documents.directory(path, raw)
        docs = {p:(count, state) for p, count, state in entries}
        paths = list(docs)
    elif batch:
        children = {quote(d.name).encode(): d for d in path.parent.iterdir() if not is_link(d) and d.is_dir()}
        names = [link[2] for link in LINK.finditer(raw)]
        if (not names or len(names) != len(set(names)) or len(names) != raw.count(b'<li><a href="')
                or any(name not in children for name in names)):
            raise ValueError('请选取完整的 HTML 批量归档，确认会话文件夹没有被移动或改名。')
        paths = [children[name]/'index.html' for name in names]
    else:
        if b'href="../index.html"' in raw:
            raise ValueError('这是批量归档中的一个会话，请选择上一级批量归档文件夹。')
        paths = [path]
    if batch and archive.session_ids is None:
        archive.session_ids = frozenset(s['username'] for s in archive.data.sessions())
    rows = []
    with ExitStack() as stack:
        shared = BatchMediaIndex(stack.enter_context(tempfile.TemporaryDirectory(prefix='moect-check-'))) if batch else None
        for entry in paths:
            cancel()
            try:
                content = None if docs else index_bytes(entry) if batch else raw
                rows.append(inspect_session(entry, content, account, archive, cancel, shared, docs.get(entry)))
            except ValueError as exc:
                if batch:
                    raise ValueError(f'{entry.parent.name} · {exc}') from exc
                raise
    if len({r['manifest']['session'] for r in rows}) != len(rows):
        raise ValueError(DAMAGED)
    return dict(path=path, checksum=hashlib.sha256(raw).digest(), rows=rows, batch=batch, account=account,
                format=paths[0].suffix[1:], entry=path if batch else paths[0])


def selected(plan, direction):
    return [row for row in plan['rows'] if row[direction] or row['repairs']]


def preview(plan, token):
    views = [r['manifest'] for r in plan['rows']]
    options = {}
    for side in ('before', 'after', 'both'):
        rows = selected(plan, side)
        options[side] = dict(added=sum(r[side] for r in rows), changed=len(rows),
                             repaired=sum(len(r['repairs']) for r in rows),
                             legacy=any(r['legacy'] for r in rows),
                             remote=any(r[side] and r['manifest']['export_options']['allow_remote_media'] for r in rows))
    choices = [dict(direction=side, **options[side]) for side in ('before','after') if options[side]['added']]
    if len(choices) == 2 or (not choices and options['both']['repaired']):
        choices.append(dict(direction='both', **options['both']))
    return dict(token=token, name='批量归档' if plan['batch'] else views[0]['name'],
                updated_at=max(v['exported_at'] for v in views), count=sum(v['count'] for v in views),
                batch=len(views) if plan['batch'] else 0, choices=choices,
                before=options['before']['added'], after=options['after']['added'], **options['both'])


def publish(plan, changes):
    """Commit each viewer atomically and the batch directory last. Roll back on errors."""
    entry = plan['path']
    # Use a stable file shared by all writers, including batches changing different sessions.
    document = plan['format'] in documents.FORMATS
    directory = plan['batch'] or document
    guard = assets(plan['rows'][0]['path']) / ('resource-report.jsonl' if document else 'builtin-faces.js')
    if is_link(guard) or not guard.is_file():
        raise ValueError(DAMAGED)
    with guard.open('rb') as lock:
        try:
            if os.name == 'nt':
                import msvcrt
                lock.seek(0, os.SEEK_END)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError('暂时无法锁定归档，请等待其他更新完成后重试。') from exc
        raw = checked_index(plan)
        staged = {row['path']:(out, group) for row, out, group in changes}
        size_delta = 0
        backups = []
        with ExitStack() as rollback:
            for row in plan['rows']:
                current = row['path']
                old = checked_index(row) if directory else raw
                if current not in staged:
                    continue
                out, group = staged[current]
                target = assets(current)/group
                size_delta -= row['file_stamp'][0] if document else len(old)
                if os.path.lexists(target):
                    raise ValueError(STALE)
                # Keep the original beside this generation until the directory commits.
                # Even a failed rollback must survive automatic staging cleanup.
                backup = out/('.moect-previous' + current.suffix)
                if document:
                    page = out.parent/current.name
                    try:
                        os.link(current, backup)
                    except OSError:
                        shutil.copyfile(current, backup)
                else:
                    page = out.parent/'publish.html'
                    if directory:
                        backup.write_bytes(old)
                    (out/'index.html').rename(page)
                out.rename(target)
                try:
                    os.replace(page, current)
                except BaseException:
                    target.rename(out)
                    raise
                if directory:
                    backups.append(target/backup.name)
                    rollback.callback(_restore, target/backup.name, current, target, out)
            if directory:
                if document:
                    updated = documents.updated_directory(raw, plan['rows'])
                else:
                    counts = {quote(r['path'].parent.name).encode(): str(r['manifest']['count']).encode()
                              for r in plan['rows']}
                    updated = LINK.sub(lambda m:m[1] + counts[m[2]] + m[3], raw)
                index = changes[0][1].parent/'directory.html'
                size_delta += index.write_bytes(updated) - len(raw)
                os.replace(index, entry)
            rollback.pop_all()
        for backup in backups:
            with suppress(OSError):
                backup.unlink()
        return size_delta


def _restore(backup, current, target, out):
    try:
        os.replace(backup, current)
    except OSError as exc:
        raise ValueError(f'归档被占用，未能自动还原。原文件已保存在会话归档的 {target.name}/{backup.name}。') from exc
    target.rename(out)
