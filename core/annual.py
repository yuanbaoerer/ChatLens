"""Explicit, account-scoped reads for the built-in annual report."""
import base64
import io
import itertools
import math
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

from wx4 import WECHAT_TIME_ZONE
from wx4.message_schema import message_table
from wx4.reader import Wx4Data

from .demo import DemoArchive
from .export_options import is_system_message


FIRST_YEAR, END_YEAR = 2011, 2100
READ_TIMEOUT = 15 * 60
MAX_POSTER_URL = 8 * 1024 * 1024
POSTER_PREFIX = 'data:image/png;base64,'
POSTER_SIZE = (1080, 1440)


def _start(year):
    return int(datetime(year, 1, 1, tzinfo=WECHAT_TIME_ZONE).timestamp())


def _sessions(archive, snapshot, hidden, check):
    """Resolve identities in this snapshot, including retained-chat aliases."""
    excluded = {Wx4Data.msg_table_for(uid) for uid in hidden}
    demo = isinstance(archive, DemoArchive)
    if not demo and archive.data.wxid:
        excluded.add(Wx4Data.msg_table_for(archive.data.wxid))
    names = (snapshot.names if snapshot else
             {row['username']:row.get('display') or row['username'] for row in archive.sessions()})
    # Retained aliases and resolved contacts can refer to the same physical
    # table. Prefer the resolved identity regardless of the session list order.
    identities = {}
    for uid in names:
        check()
        table = Wx4Data.msg_table_for(uid)
        if table not in excluded and (table not in identities or not uid.startswith('local-msg:')):
            identities[table] = uid
    for table, uid in identities.items():
        check()
        display = names[uid]
        if demo:
            if uid == 'demo_file':
                continue
            category = 'group' if uid.endswith('@chatroom') else 'friend'
        else:
            if uid == 'local-msg:' + table[4:]:
                # Count visible history without inventing a friend or group.
                yield dict(username=uid, display=display, is_group=False, retained=True)
                continue
            category = archive.data.session_category(uid)
        if category in ('group', 'friend'):
            yield dict(username=uid, display=display, is_group=category == 'group')


def _private(session):
    return not session['is_group'] and not session.get('retained')


def _bounds(year):
    return dict(start=_start(year), end=math.nextafter(_start(year + 1), -math.inf))


def _years(archive, uid, check):
    if isinstance(archive, DemoArchive):
        return {datetime.fromtimestamp(row['create_time'], WECHAT_TIME_ZONE).year
                for row in archive.messages(uid, cancel=check) if not is_system_message(row)}
    data = archive.data
    result, ambiguous = set(), set()
    table = data.msg_table_for(uid)
    for db in data.msg_dbs:
        check()
        physical = message_table(data.tables_of(db), table)
        if not physical:
            continue
        # Project only timestamps and base types from the reader's normalized
        # schema. Truncate before strftime to avoid rounding 23:59:59.9999 up.
        source = data.message_rows(db, physical)
        sql = f"""SELECT DISTINCT CAST(strftime('%Y', CAST(create_time AS INTEGER),
                                               'unixepoch', '+8 hours') AS INTEGER),
                         (local_type & 4294967295) IN (1, 3, 34, 42, 43, 47, 48, 50, 62, 11000)
                  FROM {source}
                  WHERE typeof(create_time) IN ('integer', 'real')
                    AND create_time >= ? AND create_time < ?
                    AND (coalesce(local_type, 0) & 4294967295) NOT IN (10000, 10002)"""
        with closing(db.execute(sql, (_start(FIRST_YEAR), _start(END_YEAR)))) as cursor:
            for year, ordinary in cursor:
                (result if ordinary else ambiguous).add(year)
    # An app message can be a system pat or a real media card. For years
    # containing only ambiguous rows, stop at the first countable message.
    for year in ambiguous - result:
        with closing(_messages(archive, uid, _bounds(year), check)) as messages:
            if next(messages, None) is not None:
                result.add(year)
    return result


def _messages(archive, uid, bounds, check):
    with closing(archive.messages(uid, bounds, cancel=check, for_export=True, for_stats=True)) as messages:
        for msg in messages:
            if is_system_message(msg):
                continue
            # Never expose raw XML, identity maps, media references or database IDs.
            yield dict(create_time=int(msg['create_time']), kind=msg['kind'],
                       is_sender=msg['is_sender'],
                       text=msg['text'] if msg['kind'] in ('text', 'quote') else '')


def _streams(archive, sessions, year, check):
    bounds = _bounds(year)
    for session in sessions:
        check()
        with closing(_messages(archive, session['username'], bounds, check)) as messages:
            yield session, messages


def _request_id(payload):
    value = payload.get('requestId')
    if not isinstance(value, str) or not 1 <= len(value) <= 128:
        raise ValueError('年度报告请求编号无效。')
    return value


def _selection(payload):
    mode, year = payload.get('mode'), payload.get('year')
    if type(year) is not int or not FIRST_YEAR <= year < END_YEAR:
        raise ValueError('年度报告年份无效。')
    if mode not in ('personal', 'pair'):
        raise ValueError('年度报告类型无效。')
    return mode, year


def _poster(url):
    from PIL import Image

    if not isinstance(url, str) or len(url) > MAX_POSTER_URL or not url.startswith(POSTER_PREFIX):
        raise ValueError('年报海报格式或大小无效，请重新生成。')
    try:
        raw = base64.b64decode(url[len(POSTER_PREFIX):], validate=True)
        with Image.open(io.BytesIO(raw), formats=['PNG']) as image:
            if image.size != POSTER_SIZE or image.is_animated:
                raise ValueError()
            image.verify()
        # Copy only visible pixels. Do not preserve text, EXIF or transparent RGB data.
        with Image.open(io.BytesIO(raw), formats=['PNG']) as image:
            pixels = image.convert('RGBA')
        clean = Image.new('RGB', POSTER_SIZE, 'white')
        clean.paste(pixels, mask=pixels.getchannel('A'))
        output = io.BytesIO()
        clean.save(output, format='PNG')
        return output.getvalue()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise ValueError('请重新生成 1080 × 1440 像素的 PNG 年报海报。') from None


def _save_file(directory, stem, extension, data):
    directory.mkdir(parents=True, exist_ok=True)
    for index in itertools.count(1):
        suffix = f' ({index})' if index > 1 else ''
        path = directory / f'{stem}{suffix}.{extension}'
        try:
            stream = path.open('xb')
        except FileExistsError:
            continue
        try:
            with stream:
                stream.write(data)
        except OSError:
            path.unlink(missing_ok=True)
            raise
        return path


class AnnualReports:
    def __init__(self, service):
        self.service = service
        self._reader = threading.Lock()
        self._active = None
        self._generation = 0
        self._reports = {}

    def disable(self):
        # Called under service.lock after the preference has been saved. A quick
        # re-enable must not revive a running read or a poster being encoded.
        self._generation += 1
        self._reports.clear()
        if self._active:
            self._active[1].set()

    def _require_enabled(self):
        if not self.service.config['annual_enabled']:
            raise ValueError('请先在插件页启用个人与双人年报。')

    def _stamp(self, scope):
        svc = self.service
        self._require_enabled()
        svc._check_session_scope(scope)
        return (scope, svc._library_epoch, self._generation,
                tuple(svc.config['hidden_sessions'].get(scope, ())))

    def save(self, payload, *, html=False):
        svc = self.service
        scope = payload.get('scope') or ''
        with svc.cache_access():
            with svc.lock:
                stamp = self._stamp(scope)
                # Both exports use the same frozen identity, never a client-supplied name or path.
                if html and set(payload) != {'scope', 'reportId'}:
                    raise ValueError('年报导出参数无效。')
                for token, origin, (title, snapshot) in self._reports.values():
                    if token == payload.get('reportId') and origin == stamp:
                        break
                else:
                    raise ValueError('年报已失效，请重新生成后导出。')

            if html:
                from .annual_html import render
                data = render(svc.assets.parent/'ui-qce'/'annual', title, snapshot, svc.export_theme())
            else:
                data = _poster(payload.get('png'))

            with svc.lock:
                if stamp != self._stamp(scope) or svc._closed or getattr(svc, '_updating', False):
                    raise ValueError('年报已关闭或聊天快照已更换，请重新生成年报。')
                try:
                    directory = Path(svc.config['export_dir']).resolve()
                    if directory.is_relative_to(svc.plugins.root):
                        raise ValueError('请将导出位置设置到插件目录之外。')
                    extension = 'html' if html else 'png'
                    path = _save_file(directory, title, extension, data)
                except (OSError, RuntimeError):
                    raise ValueError('无法保存年报，请检查导出目录权限和可用空间。') from None
                # Register the actual numbered filename only after the write has succeeded.
                try:
                    svc._new_job('export', path.name, category='annual', format=extension,
                                 status='completed', progress=100, count=1, detail='已保存年报',
                                 folder=str(directory), files=[dict(name=path.name, path=str(path))])
                except (OSError, ValueError) as exc:
                    raise ValueError(f'{path.name} 已保存，但任务记录写入失败。') from exc
                return {'name':path.name}

    def cancel(self, payload):
        request = _request_id(payload)
        with self.service.lock:
            if self._active and self._active[0] == request:
                self._active[1].set()
                return {'cancelled':True}
            return {'cancelled':False}

    @contextmanager
    def _read(self, payload):
        svc = self.service
        request = _request_id(payload) if 'requestId' in payload else None
        cancelled = threading.Event()
        with svc.lock:
            self._require_enabled()
            scope = svc._check_session_scope(payload.get('scope') or '')
            library, epoch = svc.library, svc._library_epoch
            hidden = tuple(svc.config['hidden_sessions'].get(scope, ()))
            snapshot = svc._session_snapshot
            if snapshot and snapshot.root != library.get('root', ''):
                snapshot = None
            if self._active and self._active[2] == epoch and not self._active[1].is_set():
                raise ValueError('正在读取年度报告，请稍候。')
            self._active = (request, cancelled, epoch)
        deadline = time.monotonic() + READ_TIMEOUT
        next_check = 0

        def check(force=False):
            nonlocal next_check
            if cancelled.is_set():
                raise ValueError('已取消年度报告。')
            now = time.monotonic()
            if not force and now < next_check:
                return
            if now >= deadline:
                raise ValueError('年度报告读取超时，请稍后重试。')
            next_check = now + 0.2
            with svc.lock:
                if svc._closed or getattr(svc, '_updating', False) or epoch != svc._library_epoch:
                    raise ValueError('聊天快照已更换或关闭，请重新打开年度报告。')
                svc._check_session_scope(scope)
                if hidden != tuple(svc.config['hidden_sessions'].get(scope, ())):
                    raise ValueError('隐藏会话列表已变化，请重新打开年度报告。')

        # A large SQLite sort or DISTINCT can run for seconds before the first
        # result reaches Python. Interrupt it on the same account/cancel checks.
        def interrupt():
            try:
                check()
            except ValueError:
                return 1
            return 0

        try:
            with self._reader:
                check(True)
                with svc.read_archive(library) as archive:
                    if not isinstance(archive, DemoArchive):
                        for db in archive.data.msg_dbs:
                            db.set_progress_handler(interrupt, 20000)
                    sessions = _sessions(archive, snapshot, hidden, check)
                    yield archive, sessions, check
                with svc.lock:
                    check(True)
                    self._active = None
        except sqlite3.Error:
            check(True)
            raise ValueError('无法读取聊天记录，请检查备份后重试。') from None
        finally:
            with svc.lock:
                if self._active and self._active[1] is cancelled:
                    self._active = None

    def options(self, payload):
        with self._read(payload) as (archive, sessions, check):
            years, friends = set(), []
            for session in sessions:
                uid = session['username']
                available = _years(archive, uid, check)
                years.update(available)
                if available and _private(session):
                    friends.append(dict(username=uid, display=session['display'],
                                        years=sorted(available, reverse=True)))
            return dict(years=sorted(years, reverse=True), friends=friends)

    def report(self, payload):
        mode, year = _selection(payload)
        uid = payload.get('session')
        if mode == 'pair' and (not isinstance(uid, str) or not uid):
            raise ValueError('请选择一位私聊好友。')
        with self._read(payload) as (archive, sessions, check):
            if mode == 'pair':
                sessions = [row for row in sessions if row['username'] == uid and _private(row)]
                if not sessions:
                    raise ValueError('请选择当前账号中未隐藏的私聊好友。')
            check(True)
            from .annual_stats import build_report
            with closing(_streams(archive, sessions, year, check)) as streams:
                result = build_report(year, streams, mode)
            if result.get('total'):
                from .annual_html import snapshot
                from secrets import token_urlsafe
                with self.service.lock:
                    check(True)
                    result['partialShards'] = len((self.service.library or {}).get('excluded_shards', ()))
                    # One report per mode allows returning from a pair to the personal report.
                    token = token_urlsafe(16)
                    self._reports[mode] = (token, self._stamp(payload['scope']), snapshot(result))
                    result['reportId'] = token
            return result
