"""Disposable per-account MCP data. The desktop owns migration and cleanup."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace

from . import storage
from .paths import is_link

MAX_RESULTS = 64
MAX_RESULT_BYTES = 65536
MAX_BYTES = 2 * 1024**3
RESERVE = 64 * 1024**2


def location(config, group):
    # Read this only under mcp_lock: a migration can change the directory while waiting.
    settings = json.loads(config.read_text(encoding='utf-8-sig'))
    base = config.parent.resolve()
    root = Path(settings.get('storage_dir') or base)
    storage.managed_root(SimpleNamespace(root=base, config=settings), root)
    folder = root/'mcp-cache'/group
    db = folder/'history.sqlite'
    for path in (folder.parent, folder):
        if os.path.lexists(path):
            storage.checked_path(path)
            if not path.is_dir():
                raise OSError('MCP 缓存目录不可用。')
    for suffix in ('', '-wal', '-shm', '-journal'):
        file = db.with_name(db.name+suffix)
        if os.path.lexists(file) and (is_link(file) or not file.is_file() or file.stat().st_nlink != 1):
            raise OSError('MCP 缓存路径异常。')
    limit = settings.get('storage_limit_gb')
    return db, min(MAX_BYTES, limit * 1024**3) if limit and storage.valid_limit(limit) else MAX_BYTES


@contextmanager
def connection(config, group, *, read_only=False, existing=False):
    with storage.mcp_lock(config.parent):
        path, cap = location(config, group)
        if (read_only or existing) and not path.exists():
            yield None, 0
            return
        if not read_only:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            storage.checked_path(path.parent)
        size = path.stat().st_size if path.exists() else 0
        mode = 'ro' if read_only else 'rwc'
        with closing(sqlite3.connect(path.as_uri()+'?mode='+mode, uri=True, timeout=0.3)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA trusted_schema=OFF')
            if read_only:
                yield db, size
                return
            if os.name != 'nt':
                path.chmod(0o600)
            room = shutil.disk_usage(path.parent).free - RESERVE
            if room <= 0:
                raise OSError('缓存磁盘空间不足。')
            page = db.execute('PRAGMA page_size').fetchone()[0]
            db.execute(f'PRAGMA max_page_count={max(1, min(cap, size+room)//page)}')
            with db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('CREATE TABLE IF NOT EXISTS meta (revision TEXT, indexed INTEGER, total INTEGER)')
                db.execute('CREATE TABLE IF NOT EXISTS results (key TEXT PRIMARY KEY, payload BLOB)')
                yield db, size


def metadata(db):
    row = db.execute('SELECT revision,indexed,total FROM meta').fetchone()
    if row and row['indexed']:
        count = db.execute("""SELECT count(*) FROM sqlite_master WHERE type='table'
                              AND name IN ('ix_sources','ix_rows','ix_terms')""").fetchone()[0]
        if count != 3:
            raise sqlite3.DatabaseError('MCP 索引不完整。')
    return row


def status(config, group, revision):
    with connection(config, group, read_only=True) as (db, size):
        ready = current = False
        count = total = 0
        if db is not None and db.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone():
            row = metadata(db)
            if row:
                current = row['revision'] == revision
                ready = bool(row['indexed'])
                if current:
                    count = db.execute('SELECT count(*) FROM results').fetchone()[0]
                    total = row['total']
        return dict(revision=revision, indexed=ready, current=current, messages=total,
                    cached_queries=count, bytes=size)


def prepare(db, revision, sync, *, build=False):
    old = metadata(db)
    indexed = bool(old and old['indexed'])
    if old and old['revision'] == revision and (indexed or not build):
        return indexed, dict(total=old['total'], added=0, deleted=0, reused=old['total'])
    indexed = build or indexed
    stats = sync() if indexed else {'total': 0}
    db.execute('DELETE FROM results')
    db.execute('DELETE FROM meta')
    db.execute('INSERT INTO meta VALUES(?,?,?)', (revision, indexed, stats['total']))
    return indexed, stats


def cached(db, key):
    row = db.execute('SELECT payload FROM results WHERE key=?', (key,)).fetchone()
    if row:
        result = json.loads(row[0]) if isinstance(row[0], (bytes, str)) else None
        if not isinstance(result, dict):
            raise ValueError('缓存内容无效。')
        return result


def store(db, key, result):
    payload = json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode()
    if len(payload) <= MAX_RESULT_BYTES:
        db.execute('DELETE FROM results WHERE rowid IN (SELECT rowid FROM results ORDER BY rowid DESC LIMIT -1 OFFSET ?)',
                   (MAX_RESULTS-1,))
        db.execute('INSERT INTO results VALUES(?,?)', (key, payload))
