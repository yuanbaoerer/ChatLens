"""Stream Moect JSON documents. The companion directory owns the update state."""
import base64
import hashlib
import json
import os
import re
from contextlib import closing
from itertools import chain, islice
from urllib.parse import quote, unquote

from .incremental_media import apply_patches, gap
from .json_records import layout, iter_records
from .streaming import json_line

FORMATS = ('json', 'jsonl')
MARK = b'\n<!-- Moect-JSON-1 '
LINK = re.compile(r'(<li><a href="([^"]+\.jsonl?)">[^<]*</a><span>)([0-9]+)( 条 · (JSONL?)</span></li>)'.encode())
INVALID = '请保留完整的 JSON 或 JSONL 会话归档文件夹，批量归档请选择最外层目录。'


def seal(page, states):
    # Keep checkpoints outside the user-facing JSON schema, including the metadata line.
    payload = base64.b64encode(json.dumps(states, separators=(',', ':')).encode())
    body = page + MARK + payload
    result = body + b' ' + hashlib.sha256(body).hexdigest().encode() + b' -->'
    if len(result) > 64 * 1024**2:
        raise ValueError('会话目录过大，请分批导出。')
    return result


def directory(path, raw):
    page, marker, tail = raw.rpartition(MARK)
    states = None
    if marker:
        payload, _, checksum = tail.partition(b' ')
        if checksum != hashlib.sha256(page + MARK + payload).hexdigest().encode() + b' -->':
            raise ValueError(INVALID)
        try:
            states = json.loads(base64.b64decode(payload, validate=True))
        except (ValueError, RecursionError):
            raise ValueError(INVALID) from None
    else:
        page = raw
    links = list(LINK.finditer(page))
    if (not links or len(links) != page.count(b'<li><a href="')
            or marker and (not isinstance(states, list) or len(states) != len(links)
                           or any(not isinstance(item, dict) for item in states))):
        raise ValueError(INVALID)
    entries = []
    for i, link in enumerate(links):
        name = unquote(link[2])
        parts = name.split('/')
        if (len(parts) > 2 or any(p in ('', '.', '..') for p in parts)
                or any(c in name for c in '\\:\0') or quote(name).encode() != link[2]
                or len(link[3]) > 18 or link[5] != links[0][5]
                or not name.endswith('.' + link[5].decode().lower())):
            raise ValueError(INVALID)
        file = path.parent / name
        try:
            if file.resolve() != file or not file.is_file():
                raise ValueError(INVALID)
        except (OSError, RuntimeError):
            raise ValueError(INVALID) from None
        entries.append((file, int(link[3]), states[i] if marker else None))
    batch = entries[0][0].parent != path.parent
    if (len({p for p, _, _ in entries}) != len(entries) or not batch and len(entries) != 1
            or any((p.parent != path.parent) != batch for p, _, _ in entries)):
        raise ValueError(INVALID)
    return entries, batch


def updated_directory(raw, rows):
    counts = iter(str(row['manifest']['count']).encode() for row in rows)
    page = LINK.sub(lambda m: m[1] + next(counts) + m[4], raw.split(MARK, 1)[0])
    return seal(page, [state(row['manifest']) for row in rows])


def state(view):
    try:
        return {k:view[k] for k in ('incremental', 'resource_summary', 'start_time', 'end_time', 'gaps', 'digest')}
    except KeyError:
        raise ValueError(INVALID) from None


def digest(path, cancel):
    checksum = hashlib.sha256()
    with path.open('rb') as stream:
        while block := stream.read(1024**2):
            cancel()
            checksum.update(block)
    return checksum.hexdigest()


def read_view(file, count, saved, cancel):
    meta, _, _ = layout(file, count)
    checksum = digest(file, cancel)
    if not isinstance(meta, dict) or 'incremental' in meta:
        raise ValueError(INVALID)
    if saved is None:
        saved = dict(resource_summary={}, start_time=None, end_time=None, gaps=False, digest=checksum)
    elif (not isinstance(saved, dict) or saved.get('digest') != checksum
          or not isinstance(saved.get('incremental'), dict) or type(saved.get('gaps')) is not bool):
        raise ValueError(INVALID)
    else:
        saved = state(saved)
    return {**meta, **saved, 'count': count}


def write_document(path, meta, records, update, progress, cancel):
    """Only render new messages. Copy the old body in blocks unless attachments changed."""
    lines = path.suffix == '.jsonl'
    previous = update.previous if update else {}
    total = added = 0
    records = iter(records)
    first = next(records, None)  # Completes the history check and finds the new start.
    if first is not None:
        records = chain((first,), records)
    if previous and update.source.first_time is not None:
        meta['filters']['start'] = update.source.first_time
    checksum = hashlib.sha256()
    gaps = False
    with path.open('xb', buffering=1024**2) as stream:
        def write(data):
            stream.write(data)
            if update:
                checksum.update(data)

        def emit(row):
            nonlocal total, gaps
            if update and not gaps:
                gaps = gap(row)
            if lines:
                write(json_line(row).encode())
            else:
                write((b',' if total else b'') + json.dumps(row, ensure_ascii=False).encode())
            total += 1

        def insert(rows):
            nonlocal added
            for row in rows:
                emit(row)
                added += 1
                if added % 200 == 0:
                    progress(added)

        write(json_line({'metadata': meta}).encode() if lines else
              b'{"metadata":' + json.dumps(meta, ensure_ascii=False).encode() + b',"messages":[')
        if previous:
            insert(islice(records, update.before))
            old_count = previous['count']
            if update.patches:
                with closing(iter_records(update.path, old_count, cancel)) as history:
                    for pos, row in enumerate(history):
                        if pos in update.patches:
                            apply_patches(row, update.patches[pos])
                        emit(row)
            elif old_count:
                _, offset, remaining = layout(update.path, old_count)
                if total and not lines:
                    write(b',')
                with update.path.open('rb') as old:
                    old.seek(offset)
                    while remaining:
                        cancel()
                        data = old.read(min(1024**2, remaining))
                        if not data:
                            raise ValueError(INVALID)
                        write(data)
                        remaining -= len(data)
                gaps |= previous['gaps']
                total += old_count
        insert(records)
        if not lines:
            write(b'],"count":' + str(total).encode() + b'}')
        stream.flush()
        os.fsync(stream.fileno())
    if update:
        update.document = dict(meta, count=total, gaps=gaps, digest=checksum.hexdigest())
    return added
