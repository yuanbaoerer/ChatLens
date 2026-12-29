"""Incremental, contentless FTS index. The caller owns the cache lock and transaction."""
from contextlib import closing
from hashlib import blake2b
import json
import marshal
import sqlite3

from . import mcp_history as history
from wx4.message_schema import message_table
from .data import time_bounds


def _tokens(folded):
    # A phrase of code points matches a contiguous substring, including punctuation.
    return ' '.join(map(hex, map(ord, folded)))


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ix_sources(
        id INTEGER PRIMARY KEY, session TEXT NOT NULL, shard INTEGER NOT NULL, UNIQUE(session,shard))""")
    db.execute("""CREATE TABLE IF NOT EXISTS ix_rows(
        id INTEGER PRIMARY KEY, source INTEGER NOT NULL, local_id INTEGER NOT NULL,
        create_time, direction TEXT NOT NULL, stamp BLOB NOT NULL, UNIQUE(source,local_id))""")
    option = ',contentless_delete=1' if sqlite3.sqlite_version_info >= (3,43) else ''
    db.execute(f"""CREATE VIRTUAL TABLE IF NOT EXISTS ix_terms
        USING fts5(chars, content='', tokenize='ascii'{option})""")


def _previous(db, source):
    # Never mutate a table with its read cursor still active. Bound memory per chat.
    lower = -(1 << 63)
    while lower < 1 << 63:
        chunk = db.execute("""SELECT local_id,id,stamp FROM ix_rows WHERE source=? AND local_id>=?
                              ORDER BY local_id LIMIT 512""", (source,lower)).fetchall()
        yield from chunk
        if len(chunk) < 512:
            return
        lower = chunk[-1][0] + 1


class _Rebuild(Exception):
    pass


def _digest(*parts):
    return blake2b(marshal.dumps(parts, 2), digest_size=16).digest()


def _stamp(raw, names, owner, is_group, context):
    # Ordinary text cannot depend on an unrelated contact being added. Resolve
    # names conservatively for group prefixes, compressed text and rich messages.
    if raw['local_type'] == 1:
        sender = names.get(raw['real_sender_id'])
        body = raw['message_content']
        if not is_group or (isinstance(body, str) and not raw['compress_content'] and
                            ('\n' not in body or (sender and body.lstrip().startswith(f'{sender}:\n')))):
            return _digest(owner, sender, tuple(raw))
    return _digest(context, tuple(raw))


def _update(db, data, sessions):
    # A table created before SQLite 3.43 remains insert-only even after an upgrade.
    schema = db.execute("SELECT sql FROM sqlite_master WHERE name='ix_terms'").fetchone()[0]
    can_delete = 'contentless_delete=1' in schema
    added = deleted = reused = 0

    def remove(row_id):
        nonlocal deleted
        if not can_delete:
            raise _Rebuild(added)
        db.execute('DELETE FROM ix_terms WHERE rowid=?', (row_id,))
        db.execute('DELETE FROM ix_rows WHERE id=?', (row_id,))
        deleted += 1

    previous = {(sid,shard):num for sid,shard,num in db.execute('SELECT session,shard,id FROM ix_sources')}
    # Sender aliases and contact labels affect group prefixes and system message text.
    labels = _digest(data.wxid, [(uid, data.name_of(uid), row.get('alias'))
                                  for uid,row in sorted(data.contacts.items()) if not uid.startswith('#id:')],
                     [(uid, data.name_of(uid)) for uid in sorted(data.rooms)])
    for shard, con in enumerate(data.msg_dbs):
        names = data._name2id(con)
        context = _digest(labels, sorted(names.items()))
        for session in sessions:
            sid = session['username']
            table = message_table(data.tables_of(con), data.msg_table_for(sid))
            if not table:
                continue
            source = previous.pop((sid,shard), None)
            if source is None:
                source = db.execute('INSERT INTO ix_sources(session,shard) VALUES(?,?)',(sid,shard)).lastrowid
            is_group = sid.endswith('@chatroom')
            group = _digest(context, sorted(data.room_members.get(sid, ())))
            old_rows = _previous(db, source)
            old = next(old_rows, None)
            last = None
            with closing(con.execute(f'SELECT * FROM {data.message_rows(con, table)} ORDER BY local_id')) as rows:
                for raw in rows:
                    local_id = raw['local_id']
                    if type(local_id) is not int or (last is not None and local_id <= last):
                        raise sqlite3.DataError('消息编号无效或重复。')
                    last = local_id
                    while old and old[0] < local_id:
                        remove(old[1])
                        old = next(old_rows, None)
                    stamp = _stamp(raw, names, data.wxid, is_group, group)
                    if old and old[0] == local_id:
                        prior, old = old, next(old_rows, None)
                        if prior[2] == stamp:
                            reused += 1
                            continue
                        remove(prior[1])
                    msg = data._build_msg(raw, names, sid, shard, for_export=True)
                    direction = history.direction_of(msg, data.wxid)
                    row_id = db.execute("""INSERT INTO ix_rows(source,local_id,create_time,direction,stamp)
                                           VALUES(?,?,?,?,?)""", (source,local_id,raw['create_time'],direction,stamp)).lastrowid
                    db.execute('INSERT INTO ix_terms(rowid,chars) VALUES(?,?)', (row_id,_tokens(msg['text'].casefold())))
                    added += 1
            while old:
                remove(old[1])
                old = next(old_rows, None)
    for source in previous.values():
        for _, row_id, _ in _previous(db, source):
            remove(row_id)
        db.execute('DELETE FROM ix_sources WHERE id=?', (source,))
    return dict(added=added, deleted=deleted, reused=reused, total=added+reused)


def sync(db, archive, sessions):
    _schema(db)
    try:
        return _update(db, archive.data, sessions)
    except _Rebuild as rebuild:
        removed = db.execute('DELETE FROM ix_rows').rowcount - rebuild.args[0]
        db.execute('DROP TABLE ix_terms')
        _schema(db)
        return dict(_update(db, archive.data, sessions), deleted=removed)


def _scope(sessions, filters, direction):
    selected = json.dumps([row['username'] for row in sessions])
    conditions, args = time_bounds(filters.get('start'), filters.get('end'))
    if direction != 'all':
        conditions.append('direction=?')
        args.append(direction)
    sql = """WITH scope AS MATERIALIZED (
                SELECT j.key AS pos, s.shard, s.id AS src
                FROM json_each(?) j JOIN ix_sources s ON s.session=j.value
             ) SELECT {fields} FROM {matches}ix_rows r JOIN scope ON scope.src=r.source WHERE """
    return sql + (' AND '.join(conditions) or '1'), [selected, *args]


def _match(terms):
    return ' OR '.join('"' + _tokens(term) + '"' for term in terms)


def _select(sql, fields, matched=True):
    # Stream hits from FTS instead of materializing an extra list of all matching IDs.
    join = 'ix_terms CROSS JOIN ' if matched else ''
    condition = ' AND r.id=ix_terms.rowid AND ix_terms MATCH ?' if matched else ''
    return sql.format(fields=fields, matches=join) + condition


_ORDER = ' ORDER BY create_time DESC,pos DESC,shard DESC,local_id DESC LIMIT ?'


def _example(data, session, shard, local_id, terms):
    sid = session['username']
    con = data.msg_dbs[shard]
    table = message_table(data.tables_of(con), data.msg_table_for(sid))
    if not table:
        raise sqlite3.DataError('消息表已变化。')
    raw = con.execute(f'SELECT * FROM {data.message_rows(con, table)} WHERE local_id=?', (local_id,)).fetchone()
    if raw is None:
        raise sqlite3.DataError('消息已变化。')
    msg = data._build_msg(raw, data._name2id(con), sid, shard, for_export=True)
    text = msg['text'].casefold()
    pos = min((p for term in terms if (p := text.find(term)) >= 0), default=-1)
    if pos < 0:
        raise sqlite3.DataError('索引与原文不符。')
    return history.excerpt(msg, session, data.wxid, pos)


def search(db, archive, sessions, filters, direction, term, limit, before):
    sql, args = _scope(sessions, filters, direction)
    sql = _select(sql, 'pos,shard,local_id')
    args.append(_match([term]))
    if before:
        ts = history._boundary(archive.data, sessions, before)
        sql += """ AND ((create_time IS NULL AND ? IS NOT NULL) OR create_time < ?
                         OR (create_time IS ? AND (pos,shard,local_id) < (?,?,?)))"""
        args.extend([ts,ts,ts,*before])
    rows = db.execute(sql + _ORDER, [*args,limit+1]).fetchall()
    cursor = tuple(rows[limit-1]) if len(rows) > limit else None
    return [_example(archive.data, sessions[pos], shard, lid, [term])
            for pos,shard,lid in rows[:limit]], cursor


def analyze(db, archive, sessions, filters, direction, terms, top, samples):
    sql, args = _scope(sessions, filters, direction)

    def counts(phrase=None):
        stmt = _select(sql, 'pos,count(*)', matched=bool(phrase))
        return dict(db.execute(stmt + ' GROUP BY pos', [*args,phrase] if phrase else args))

    totals = counts()
    per_term = {label: counts(_match([term])) for label, term in terms.items()}
    phrase = _match(terms.values())
    hits = next(iter(per_term.values())) if len(terms)==1 else counts(phrase) if terms else totals
    ranked = sorted(hits, key=lambda p: (-hits[p], p))[:top]
    examples = {pos: [] for pos in ranked}
    if samples and terms and ranked:
        # Rank once across the selected chats, not a complete FTS scan for each chat.
        fields = """pos,shard,local_id,row_number() OVER (
            PARTITION BY pos ORDER BY create_time DESC,shard DESC,local_id DESC) AS n"""
        stmt = _select(sql, fields) + ' AND pos IN (SELECT value FROM json_each(?))'
        query = f'SELECT pos,shard,local_id FROM ({stmt}) WHERE n<=? ORDER BY pos,n'
        for pos, shard, lid in db.execute(query, [*args, phrase, json.dumps(ranked), samples]):
            examples[pos].append(_example(archive.data, sessions[pos], shard, lid, terms.values()))

    best = []
    for pos in ranked:
        session = sessions[pos]
        best.append(dict(session_id=session['username'], name=session['display'], category=session['category'],
                         messages=totals[pos], matched=hits[pos], samples=examples[pos],
                         by_keyword={label:n[pos] for label,n in per_term.items() if pos in n}))
    return dict(sessions_scanned=len(sessions), sessions_matched=len(hits), messages=sum(totals.values()),
                matched=sum(hits.values()), by_keyword={label:sum(n.values()) for label,n in per_term.items()},
                omitted=len(hits)-len(best), top_sessions=best)
