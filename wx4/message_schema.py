"""Known SQLite layouts for the desktop reader and Finder's normalized views."""
import re
import sqlite3
from contextlib import closing

# Tuple order is part of the raw row checkpoint of existing HTML archives.
_FIELDS = ('local_id','server_id','local_type','sort_seq','real_sender_id',
           'create_time','message_content','compress_content','packed_info_data')
_SESSION = ('username','last_timestamp','sort_timestamp','unread_count','summary',
            'last_msg_sender','last_msg_type')
_VOICE = ('svr_id','voice_data','create_time','chat_name_id')
_ALIASES = {'server_id': ('msg_svr_id','msgsvrid'), 'local_type': ('msg_type','msgtype','type'),
            'real_sender_id': ('sender_id','senderid'), 'create_time': ('timestamp',),
            'message_content': ('str_content','strcontent','content'),
            'packed_info_data': ('extra_buffer','extrabuffer'),
            'username': ('user_name',), 'svr_id': ('server_id','serverid','msg_svr_id','msgsvrid')}
_TABLE = re.compile(r'(Biz)?Msg_([0-9a-f]{32})', re.I | re.ASCII)
_STANDARD = {n.lower():n for n in ('SessionTable','Name2Id','ChatName2Id','VoiceInfo','contact','stranger')}


def table_name(name):
    match = _TABLE.fullmatch(name)
    if match:
        return ('BizMsg_' if match[1] else 'Msg_') + match[2].lower()
    return _STANDARD.get(name.lower(),name)


def message_table(tables, name):
    if name in tables:
        return name
    business = 'Biz' + name
    return business if business in tables else None


def optional_rows(connection, sql, args=()):
    """Keep valid metadata before a damaged page. Never use for message bodies."""
    try:
        with closing(connection.execute(sql, args)) as rows:
            yield from rows
    except sqlite3.Error:
        return


def _columns(connection, table):
    with closing(connection.execute(f'PRAGMA table_info("{table}")')) as schema:
        return {row[1].lower() for row in schema}


def _rows(connection, table, fields, required):
    """SQLite flattens the projection. Select only known identifiers, never guess a row ID."""
    columns = _columns(connection, table)
    items = []
    missing = set()
    for name in fields:
        if name in columns:
            items.append(f'"{name}" AS "{name}"')
            continue
        variants = (name.replace('_',''), *_ALIASES.get(name, ()))
        match = next((c for c in variants if c in columns), None)
        if not match:
            missing.add(name)
        items.append(f'"{match}" AS "{name}"' if match else f'NULL AS "{name}"')
    if missing.intersection(required) or {'message_content','compress_content'} <= missing:
        raise ValueError('消息表结构不受支持，请保留原始数据并更新适配层。')
    return '(SELECT ' + ','.join(items) + f' FROM "{table}")'


def message_rows(connection, table):
    if not _TABLE.fullmatch(table):
        raise ValueError('消息表名无效。')
    return _rows(connection, table, _FIELDS, ('local_id','create_time'))


def session_rows(connection):
    return _rows(connection, 'SessionTable', _SESSION, ('username',))


def voice_rows(connection):
    return _rows(connection, 'VoiceInfo', _VOICE, ('svr_id','voice_data'))


def name_map(connection, tables, *, chat=False):
    """Each database owns its own row IDs. Never combine competing numeric maps."""
    for prefix in (('ChatName2Id','Name2Id') if chat else ('Name2Id',)):
        names = [t for t in tables if re.fullmatch(prefix+r'(?:_\d+)?',t,re.I|re.ASCII)]
        if not names:
            continue
        canonical = next((t for t in names if t.lower()==prefix.lower()),None)
        if not canonical and len(names)!=1:
            return None
        table = canonical or names[0]
        columns = _columns(connection, table)
        for column in ('user_name','username'):
            if column in columns:
                return f'(SELECT rowid AS id,"{column}" AS username FROM "{table}")'
    return None
