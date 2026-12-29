"""Bounded, read-only queries over the same Archive used by Moect's previews."""
from __future__ import annotations

import heapq
from collections import Counter
from contextlib import closing
from datetime import datetime

from core.data import _TIME_ORDER
from wx4.message_schema import message_table
from wx4 import WECHAT_TIME_ZONE


def display_time(value):
    try:
        return datetime.fromtimestamp(value, WECHAT_TIME_ZONE).isoformat(timespec='seconds') if value else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def direction_of(row, owner):
    if row['kind'] == 'system':
        return 'system'
    sender = row['sender_wxid']
    if not sender:
        return 'unknown'
    if sender == owner:
        return 'outgoing'
    if sender == row['session'] or (owner and row['session'].endswith('@chatroom')):
        return 'incoming'
    return 'unknown'


def message_info(row, owner):
    return dict(message_id=row['server_id'], time=display_time(row['create_time']),
                kind=row['kind'], sender=row['sender'], direction=direction_of(row, owner))


def excerpt(row, session, owner, position):
    text = row['text']
    # A case-folded character can expand, e.g. ß -> ss. Keep the actual match in view.
    if len(text) > 240 and len(text.casefold()) != len(text):
        left = position
        for position, char in enumerate(text):
            left -= len(char.casefold())
            if left < 0:
                break
    start = max(0, position - 40)
    return dict(**message_info(row, owner), session_id=session['username'], name=session['display'],
                excerpt=('…' if start else '') + text[start:start+240] + ('…' if start+240 < len(text) else ''))


def _boundary(data, sessions, cursor):
    # Resolve the original SQLite value, including real, NULL or malformed timestamps.
    # Only the row address is sent to the client, never the raw value.
    index, shard, local_id = cursor
    if 0 <= index < len(sessions) and 0 <= shard < len(data.msg_dbs):
        table = data.msg_table_for(sessions[index]['username'])
        db = data.msg_dbs[shard]
        if physical := message_table(data.tables_of(db), table):
            pivot = db.execute(f'SELECT create_time FROM {data.message_rows(db, physical)} WHERE local_id=?', (local_id,)).fetchone()
            if pivot is not None:
                return pivot[0]
    raise ValueError('分页记录已失效')


def search(archive, sessions, filters, direction, term, limit, before):
    """Merge hits without simultaneously holding a cursor for every conversation."""
    data = archive.data
    hits = []
    boundary = _boundary(data, sessions, before) if before else None
    for index, session in enumerate(sessions):
        sid = session['username']
        seek = None
        if before:
            # At equal times, earlier sessions still have all their shards to visit.
            pivot, shard, local_id = before
            if index != pivot:
                shard = len(data.msg_dbs) if index < pivot else -1
            seek = boundary, shard, local_id
        with closing(archive._raw(sid, descending=True, before=seek, **filters)) as rows:
            for (ts, shard, local_id), raw, names in rows:
                key = (_TIME_ORDER[type(ts)], ts, index, shard, local_id)
                if len(hits) > limit and key <= hits[0][0]:
                    break
                row = data._build_msg(raw, names, sid, shard, for_export=True)
                if direction != 'all' and direction_of(row, data.wxid) != direction:
                    continue
                position = row['text'].casefold().find(term)
                if position >= 0:
                    hit = (key, excerpt(row, session, data.wxid, position))
                    if len(hits) > limit:
                        heapq.heapreplace(hits, hit)
                    else:
                        heapq.heappush(hits, hit)
    hits.sort(reverse=True)
    cursor = hits[limit-1][0][2:] if len(hits) > limit else None
    return [item for _, item in hits[:limit]], cursor


def _stats(archive, session, filters, direction, terms, samples):
    sid = session['username']
    if not terms and direction == 'all':
        total = archive.message_count(sid, filters)
        return total, total, {}, []
    owner = archive.data.wxid
    counts = Counter()
    examples = []
    total = matched = 0
    with closing(archive.messages(sid, filters, descending=True, for_export=True)) as rows:
        for row in rows:
            if direction != 'all' and direction_of(row, owner) != direction:
                continue
            total += 1
            if terms:
                text = row['text'].casefold()
                found = [label for label, term in terms.items() if term in text]
                if not found:
                    continue
                counts.update(found)
                if len(examples) < samples:
                    position = min(text.find(terms[label]) for label in found)
                    examples.append(excerpt(row, session, owner, position))
            matched += 1
    return total, matched, dict(counts), examples


def analyze(archive, sessions, filters, direction, terms, top, samples):
    counts = Counter(dict.fromkeys(terms, 0))
    messages = matched = active = 0
    best = []
    for index, session in enumerate(sessions):
        total, n, keywords, examples = _stats(archive, session, filters, direction, terms, samples)
        messages += total
        if not n:
            continue
        active += 1
        matched += n
        counts.update(keywords)
        item = dict(session_id=session['username'], name=session['display'], category=session['category'],
                    messages=total, matched=n, by_keyword=keywords, samples=examples)
        heapq.heappush(best, (n, -index, item))
        if len(best) > top:
            heapq.heappop(best)
    return dict(sessions_scanned=len(sessions), sessions_matched=active, messages=messages,
                matched=matched, by_keyword=dict(counts), omitted=active-len(best),
                top_sessions=[item for _, _, item in sorted(best, reverse=True)])
