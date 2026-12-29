"""Fill attachment gaps during the existing history check."""
import json
import re
from contextlib import closing, contextmanager

from .incremental_source import CHANGED
from .paths import is_link
from .streaming import write_payload

INVALID = '旧归档的消息分片或数据文件不完整，请使用原始归档。'
UNAVAILABLE = '待补的本地附件已变化，请重新核对后再更新。'
FAILURES = ('missing', 'encrypted', 'corrupt', 'unsupported')


def gap(message):
    forward = message.get('forward')
    if forward:
        # HTML cards point to a full JSON copy. Old cards did not record gaps.
        if 'json' in forward:
            return forward.get('gaps', True)
        return any(map(gap, forward.get('messages', ())))
    return (message.get('kind') in ('image','emoji','voice','video','file')
            and message.get('resource_status') in FAILURES
            and not any(r.get('role')=='main' and r.get('status')=='available'
                        for r in message.get('resources', ())))


def read_chunk(path, chunk):
    """Read one bounded chunk as JSON. Never run the viewer's JavaScript."""
    file = path.parent/chunk['file']
    try:
        if (is_link(file) or is_link(file.parent) or file.resolve()!=file
                or file.stat().st_size > 64 * 1024**2):
            raise ValueError(INVALID)
        text = file.read_text(encoding='utf-8-sig').strip()
        if not text.startswith('window.__wxChunk=[') or not text.endswith('];'):
            raise ValueError(INVALID)
        rows = json.loads(text[len('window.__wxChunk='):-1])
        if not isinstance(rows, list) or not 0 < len(rows) == chunk['count'] <= 500:
            raise ValueError(INVALID)
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get('resources', []), list):
                raise ValueError(INVALID)
            for resource in row.get('resources', ()):
                if (not isinstance(resource, dict) or not isinstance(resource.get('path'), str)
                        or resource.get('status') not in ('available', *FAILURES)):
                    raise ValueError(INVALID)
        return rows
    except (OSError, ValueError, TypeError, RecursionError):
        raise ValueError(INVALID) from None


def _legacy_gaps(view):
    # Old exports counted failed children but marked the parent chunk complete.
    return (not view['incremental'].get('nested_gaps')
            and any(view['resource_summary'].get(k) for k in FAILURES))


def may_have_gaps(view):
    return (_legacy_gaps(view) or view.get('gaps', False)
            or any(c.get('gaps', True) for c in view.get('chunks', ())))


def _read_forward(path, view, card):
    try:
        group, slash, name = card['json'].rpartition('/')
        file = path.parent/card['json']
        if (bool(group) != bool(slash) or group not in view['incremental']['groups']
                or not re.fullmatch(r'forward_[0-9a-f]{24}\.json', name)
                or is_link(file.parent) or is_link(file) or file.resolve() != file
                or not file.is_file() or file.stat().st_size > 64 * 1024**2):
            raise ValueError(INVALID)
        doc = json.loads(file.read_bytes())
        meta, rows = doc['metadata'], doc['messages']
        if (meta.get('forward') is not True or not isinstance(rows, list)
                or not len(rows) == card['count'] == meta['count'] <= 5000
                or meta['name'] != card['title']):
            raise ValueError(INVALID)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise ValueError(INVALID) from None
    forward = {k:card[k] for k in ('title','total','count','truncated','notice') if k in card}
    forward['messages'] = rows
    return file.parent, forward


def _keep_media(store, folder, record):
    # Subpages disallow '..'. Keep only references still used by the new page,
    # isolated from new files with the same original filename. Never edit old data.
    from .exporting import file_references
    for item, key in file_references(record):
        name = item[key]
        if not re.fullmatch(r'(?:avatars|resources/[a-z_]+|preserved)/[0-9a-f]{24}(?:\.[^/\\:\0]+)?', name):
            raise ValueError(INVALID)
        source = folder/name
        if (source.resolve() != source or not source.is_file() or is_link(source) or is_link(source.parent)
                or (name.startswith('resources/') and is_link(folder/'resources'))):
            raise ValueError(INVALID)
        item[key] = store.preserve_attachment(source)


def _candidates(store, saved, message, trail=()):
    if any(message[k] != saved.get(k) for k in ('session','server_id','create_time','kind','sender_wxid')):
        raise ValueError(CHANGED)
    if not saved.get('forward'):
        yield trail, saved, message
        return
    if message['kind'] != 'chatrecord' or len(trail) >= 6:
        raise ValueError(INVALID)
    rows = saved['forward']['messages']
    children = store.forward_record(message)['messages']
    if len(rows) != len(children) and not (saved['forward'].get('truncated') and len(rows) < len(children)):
        raise ValueError(CHANGED)
    for i, child in enumerate(rows):
        if gap(child):
            yield from _candidates(store, child, children[i], trail + (i,))


def apply_patches(row, fixes):
    for trail, patch in fixes.items():
        target = row
        for i in trail:
            target = target['forward']['messages'][i]
        target.pop('resource_status', None)
        target.pop('resource_notice', None)
        target.update(patch)


def _replacement(row, found, prefix, summary):
    # Each old attachment was counted separately. A missing main is counted
    # once more, including when the old message already displayed a thumbnail.
    statuses = [r['status'] for r in row.pop('resources', ())]
    if row['resource_status'] == 'missing':
        statuses.append('missing')
    for status in statuses:
        if not summary.get(status):
            raise ValueError(INVALID)
        summary[status] -= 1
    for resource in found['resources']:
        resource['path'] = prefix + resource['path']
    patch = {k:found[k] for k in ('resources', 'resource_notice') if k in found}
    if found['kind'] == 'voice' and found['extra'].get('voice_transcript_source'):
        patch.update(text=found['text'], extra=found['extra'])
    return patch


@contextmanager
def watch_history(source, path, view, store, *, expected=None, prefix='', progress=None, patches=None,
                  render_forward=None):
    """Join ordered gaps to source rows. Hold one chunk, never a full conversation."""
    planned = {}
    session = view['session']
    applying = expected is not None
    selected = {}
    for number, offset, _ in expected or ():
        selected.setdefault(number, set()).add(offset)
    legacy = _legacy_gaps(view)
    document = path.suffix in ('.json', '.jsonl')

    def pending_rows(rows, number, state):
        for offset, saved in enumerate(rows):
            if applying and offset not in selected[number]:
                continue
            if not gap(saved):
                continue
            record, folder = saved, None
            if not document and saved.get('forward'):
                folder, forward = _read_forward(path, view, saved['forward'])
                record = dict(saved, forward=forward)
                if not gap(record):
                    continue
            # Carry corrected old flags into the next checkpoint even when
            # the user is only adding messages and no original is available yet.
            state['gaps'] = True
            yield (number, offset), saved, record, folder

    def gaps():
        if document:
            from .json_records import iter_records
            with closing(iter_records(path, view['count'], store.cancel)) as history:
                yield from pending_rows(history, 0, view)
            return
        for number, chunk in enumerate(view['chunks']):
            needed = number in selected if applying else legacy or chunk.get('gaps', True)
            if not needed:
                continue
            store.cancel()
            rows = read_chunk(path, chunk)
            yield from pending_rows(rows, number, chunk)
            if applying:
                # A distinct name range from the new six-digit chunks. Old files
                # remain intact until (and after) publication of the new viewer.
                filename = f'c{number:012d}.js'
                content = json.dumps(rows, ensure_ascii=False).encode()
                write_payload(store.out/filename, b'window.__wxChunk=' + content + b';')
                view['chunks'][number] = dict(chunk, file=prefix+filename, gaps=any(map(gap, rows)))

    def observe(item):
        nonlocal current
        key, raw, names = item
        position, saved, record, folder = current
        if (key[1], raw['local_id']) != (saved.get('shard'), saved.get('local_id')):
            return
        message = store.data.message_fields(raw, names, session, key[1])
        fixes = {}
        for trail, old, child in _candidates(store, record, message):
            target = (*position, trail)
            if applying and target not in expected:
                continue
            found = store.enrich(child, depth=len(trail), repair=True)
            if found:
                # Text-only voice repairs use the original audio stamp, with no exported file.
                main = next(iter(found['resources']), {})
                planned[target] = (main.get('path'), main.get('size'), found.get('_media_stamp'))
            if applying:
                if not found or planned[target] != expected[target]:
                    raise ValueError(UNAVAILABLE)
                fixes[trail] = _replacement(old, found, '' if folder else prefix, view['resource_summary'])
                if progress:
                    progress(len(planned))
        if fixes:
            if document:
                patches[position[1]] = fixes
            elif folder:
                card = {'forward':record['forward']}
                _keep_media(store, folder, card)
                apply_patches(card, fixes)
                render_forward(card)
                saved.update(card)
            else:
                apply_patches(saved, fixes)
        current = next(pending, None)
        if current is None:
            source.observe = None

    with closing(gaps()) as pending:
        current = next(pending, None)
        source.observe = observe if current else None
        try:
            yield planned
            if current or (applying and len(planned)!=len(expected)):
                raise ValueError(CHANGED)
        finally:
            source.observe = None
