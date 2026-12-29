"""Read-only, bounded message access across WeChat 4.x database shards."""
import heapq
import itertools
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path
from wx4.reader import Wx4Data, backup_uri, database_files, message_db_name
from wx4.message_schema import message_table, session_rows
from .avatars import AvatarStore

# Match SQLite's native ORDER BY across shards, including damaged timestamps.
_TIME_ORDER = {type(None): 0, int: 1, float: 1, str: 2, bytes: 3}


def time_bounds(start, end):
    conditions, args = [], []
    if start is not None:
        conditions.append('create_time >= ?')
        args.append(start)
    if end is not None:
        conditions.append('create_time <= ?')
        args.append(end)
    return conditions, args


class Archive:
    def __init__(self, library, *, cache_root=None, identity_from=None, session_ids=None, shard_errors=None):
        self.session_ids = session_ids
        expected = library.get('message_files')
        excluded = set(library.get('excluded_shards', ()))
        # A partially usable shard appears in both lists. Recheck its tables
        # on reopen instead of accidentally dropping all its valid chats.
        recheck = excluded.intersection(expected or ())
        if recheck:
            shard_errors = {}
        self.data = Wx4Data(library['root'], library.get('wxid', ''),
                            account_dir=library.get('account_dir'), identity_from=identity_from,
                            shard_errors=shard_errors, excluded_shards=excluded-recheck)
        try:
            if ((expected and expected != self.data.message_files)
                    or (recheck and set(shard_errors) != recheck)):
                raise ValueError('消息库文件列表已改变，请重新打开备份或刷新快照。')
            if expected and not any(Path(p).name=='session.db' for p in excluded):
                session = self.data._db_rel('session')
                if not session or 'SessionTable' not in self.data.tables_of(self.data._conns.get(session)):
                    raise ValueError('会话库已变化，请重新打开备份或刷新快照。')
            self.data.cache_root = cache_root or library.get('storage_root')
            for con in self.data._conns.values():
                if con:
                    con.execute('PRAGMA query_only=ON')
            self.avatars = AvatarStore.for_archive(self.data)
        except BaseException:
            self.data.close()
            raise

    def profile(self):
        me=self.data.me
        return {'name':me.get('nick_name') or me.get('remark') or '微信用户',
                'wxid':self.data.wxid, 'alias':me.get('alias') or self.data.wxid,
                'avatar_url':self.avatars.ui(self.data.wxid)}

    def close(self):
        self.data.close()

    def sessions(self):
        rows = []
        for row in self.data.sessions():
            username = row['username']
            if self.data.has_messages(username):
                row['category'] = self.data.session_category(username)
                if row['is_group']:
                    row['member_count'] = self.data.rooms.get(username, {}).get('_member_count', 0)
                row['has_messages'] = True
                row['avatar_url'] = self.avatars.reference(username)
                rows.append(row)
        return rows

    def has_session(self, username):
        if not isinstance(username, str) or not username:
            return False
        if self.session_ids is not None and username in self.session_ids:
            return self.data.has_messages(username)
        return any(row['username'] == username and self.data.has_messages(username)
                   for row in self.data.sessions())

    def _raw(self, session, descending=False, before=None, start=None, end=None):
        table = self.data.msg_table_for(session)
        if before is not None:
            ts, old_shard, local_id = before
            # Cursors carry integers only. Recover an unknown time at the page boundary.
            if ts == 0 and type(old_shard) is int and 0 <= old_shard < len(self.data.msg_dbs):
                origin = self.data.msg_dbs[old_shard]
                if physical := message_table(self.data.tables_of(origin), table):
                    pivot = origin.execute(f'SELECT create_time FROM {self.data.message_rows(origin, physical)} WHERE local_id = ?', (local_id,)).fetchone()
                    if pivot is not None:
                        ts = pivot[0]
        streams = []
        with ExitStack() as cursors:
            for shard, con in enumerate(self.data.msg_dbs):
                physical = message_table(self.data.tables_of(con), table)
                if not physical:
                    continue
                rows = self.data.message_rows(con, physical)
                clauses, args = time_bounds(start, end)
                if before is not None:
                    clauses.append('((create_time IS NULL AND ? IS NOT NULL) OR create_time < ? '
                                   'OR (create_time IS ? AND (?, local_id) < (?, ?)))')
                    args.extend([ts, ts, ts, shard, old_shard, local_id])
                where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
                order = 'DESC' if descending else 'ASC'
                cursor = cursors.enter_context(closing(con.execute(
                    f'SELECT * FROM {rows}{where} ORDER BY create_time {order}, local_id {order}', args)))
                names = self.data._name2id(con)
                def stream(cur=cursor, s=shard, ns=names):
                    for row in cur:
                        yield ((row['create_time'], s, row['local_id'] or 0), row, ns)
                streams.append(stream())
            yield from heapq.merge(*streams, key=lambda item: (_TIME_ORDER[type(item[0][0])], item[0]), reverse=descending)

    def messages(self, session, options=None, descending=False, before=None, cancel=None, on_scan=None, *, for_export=False, source_check=None, for_stats=False):
        options = options or {}
        query = options.get('query', '').strip().casefold()
        kind = options.get('kind', 'all')
        start = source_check.start if source_check and source_check.start is not None else options.get('start')
        rows = self._raw(session, descending, before, start, options.get('end'))
        if source_check is not None:
            rows = source_check.pending(rows, cancel, self, session)
        scanned = 0
        with closing(rows):
            for sort_key, row, names in rows:
                if cancel:
                    cancel()
                if on_scan is not None:
                    on_scan(scanned)
                    scanned += 1
                if for_stats and not query:
                    # Keep the same chronological stream, sender resolution and kind classification.
                    msg = self.data.message_fields(row, names, session, sort_key[1], for_stats=True)
                else:
                    msg = self.data._build_msg(row, names, session, sort_key[1], for_export=for_export)
                if kind != 'all' and msg.get('kind') != kind:
                    continue
                if query and query not in (msg.get('text', '') + ' ' + msg.get('sender', '')).casefold():
                    continue
                if not for_export:
                    ts, shard, local_id = sort_key
                    msg['_cursor'] = [ts if type(ts) is int else 0, shard, local_id]
                yield msg
        if on_scan is not None:
            on_scan(scanned)

    def page(self, session, options=None, before=None, limit=60):
        with closing(self.messages(session, options, descending=True, before=before)) as messages:
            rows = list(itertools.islice(messages, limit + 1))
        more = len(rows) > limit
        rows = rows[:limit]
        return {'messages': list(reversed(rows)), 'more': more,
                'cursor': rows[-1]['_cursor'] if rows else None}

    def numbered_page(self, session, options, page, limit):
        offset=(page-1)*limit
        if options.get('query') or options.get('kind','all')!='all':
            result=[];total=0
            for msg in self.messages(session,options,descending=True):
                if offset<=total<offset+limit: result.append(msg)
                total+=1
            return result,total
        total = self.message_count(session, options)
        # Jump from whichever end requires fewer skipped rows. Only render this page.
        stop = min(total, offset + limit)
        if offset >= stop:
            return [], total
        newest_first = offset <= total - stop
        if not newest_first:
            offset, stop = total - stop, total - offset
        with closing(self._raw(session, newest_first, None, options.get('start'), options.get('end'))) as source:
            result = [self.data._build_msg(row, names, session, key[1])
                      for key, row, names in itertools.islice(source, offset, stop)]
        if not newest_first:
            result.reverse()
        return result, total

    def message_count(self, session, options, cancel=lambda: None):
        """Count source rows in the date range without parsing message bodies."""
        table = self.data.msg_table_for(session)
        clauses, args = time_bounds(options.get('start'), options.get('end'))
        condition = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        total = 0
        for con in self.data.msg_dbs:
            cancel()
            if physical := message_table(self.data.tables_of(con), table):
                source = self.data.message_rows(con, physical) if condition else f'"{physical}"'
                total += con.execute(f'SELECT count(*) FROM {source}{condition}', args).fetchone()[0]
        return total


class MissingMessageDatabase(ValueError):
    pass


def validate_root(root, *, problems=None, expected=()):
    """Keep ordinary imports strict. Partial mode is explicit and never guesses shard numbers."""
    path = Path(root).resolve()
    session = None
    messages = set()
    for database in database_files(path):
        if database.name == 'session.db':
            session = database
        elif name := message_db_name(database.name):
            messages.add(database.relative_to(path).with_name(name))
    if problems is not None:
        for rel in expected:
            relative = Path(rel)
            name = message_db_name(relative.name)
            if name and relative.with_name(name) not in messages:
                problems[str(relative)] = 'missing'
    if not messages:
        raise MissingMessageDatabase('请选择包含 session、contact、message 子目录的已解密备份。')
    if not session and (problems is None or not (path/'message').is_dir()):
        raise ValueError('请选择包含 session、contact、message 子目录的已解密备份。')
    if not session:
        problems[str(Path('session')/'session.db')] = 'missing'
        return str(path)
    try:
        with session.open('rb') as f:
            if f.read(16) != b'SQLite format 3\x00':
                raise ValueError('此目录的数据库已加密或损坏，请选择已解密的备份。')
        with closing(sqlite3.connect(backup_uri(session), uri=True)) as con:
            con.execute(f'SELECT username FROM {session_rows(con)} LIMIT 1').fetchone()
    except (OSError, sqlite3.Error, ValueError) as error:
        if problems is None:
            if isinstance(error, ValueError):
                raise
            raise ValueError('备份数据库无法读取或格式不兼容。') from error
        problems[str(session.relative_to(path))] = 'unreadable'
    return str(path)
