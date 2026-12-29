"""Built-in annual report integration using fictional SQLite shards."""
import base64
import io
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from PIL import Image, PngImagePlugin

from core import annual, annual_stats
from core.data import Archive
from core.service import Service, check_request_size
from tests.test_core import SESSION, USER, fixture
from wx4 import WECHAT_TIME_ZONE
from wx4.reader import Wx4Data


def describe_streams(year, sessions, mode):
    result = {}
    assert iter(sessions) is sessions
    for session, rows in sessions:
        assert set(session) == {'display', 'username', 'is_group'}
        assert iter(rows) is rows
        timestamps, directions, chars = [], [], 0
        for row in rows:
            assert set(row) == {'create_time', 'kind', 'is_sender', 'text'}
            assert row['kind'] != 'system'
            timestamps.append(row['create_time'])
            directions.append(row['is_sender'])
            chars += len(row['text'])
        assert timestamps == sorted(timestamps)
        if timestamps:
            result[session['username']] = dict(times=timestamps, directions=directions, chars=chars)
    return dict(mode=mode, year=year, chats=result)


def start(year):
    return int(datetime(year, 1, 1, tzinfo=WECHAT_TIME_ZONE).timestamp())


def synthetic_library(root):
    library = fixture(root, count=0)
    peers = ['friend', 'hidden', 'gh_publisher', 'filehelper', USER]
    with closing(sqlite3.connect(root/'session'/'session.db')) as db, db:
        db.executemany('INSERT INTO SessionTable VALUES (?,0,0,"")', [(uid,) for uid in peers])
    quote = ('<msg><appmsg><type>57</type><title>回复</title>'
             '<refermsg><content>quoted body</content></refermsg></appmsg></msg>')
    rows = [
        ('friend', start(2023), 1, 1, 'before'),
        ('friend', start(2024), 1, 1, '早上好'),
        ('friend', start(2024)+60, 49, 2, quote),
        ('friend', start(2025)-0.0001, 3, 999, 'private media metadata'),
        ('friend', start(2025), 1, 1, 'after'),
        ('friend', start(2022), 10000, 1, 'system'),
        ('friend', start(2020), (7 << 32) | 10002, 2, 'system'),
        ('friend', start(2024)+1, 10002, 2, 'system'),
        ('friend', 'unknown', 1, 2, 'invalid'),
        (SESSION, start(2021), 1, 2, 'old group'),
        (SESSION, start(2024)+1, 1, 2, 'group'),
    ]
    rows.extend((uid, start(year), 1, 2, 'excluded') for uid in peers[1:] for year in (2019, 2024))
    for shard in range(2):
        with closing(sqlite3.connect(root/'message'/f'message_{shard}.db')) as db, db:
            for uid in peers:
                db.execute(f'CREATE TABLE {Wx4Data.msg_table_for(uid)} AS '
                           f'SELECT * FROM {Wx4Data.msg_table_for(SESSION)} WHERE 0')
            for n, (uid, ts, kind, sender, text) in enumerate(rows[shard::2], 1):
                db.execute(f'INSERT INTO {Wx4Data.msg_table_for(uid)} VALUES (?,?,?,?,?,?,?,NULL,NULL)',
                           (n, str(n), kind, n, sender, ts, text))
    return library


def poster(size=(1080, 1440)):
    buffer = io.BytesIO()
    info = PngImagePlugin.PngInfo()
    info.add_text('Comment', 'synthetic-metadata')
    Image.new('RGBA', size, (5, 10, 15, 0)).save(buffer, format='PNG', pnginfo=info)
    return annual.POSTER_PREFIX + base64.b64encode(buffer.getvalue()).decode('ascii')


class AnnualArchiveTests(unittest.TestCase):
    def test_sharded_archive_with_built_in_statistics(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        svc = Service(Path(__file__).resolve().parents[1]/'ui', root/'state')
        self.addCleanup(svc.shutdown)
        svc.call('settings', dict(annual_enabled=True))
        svc.library = svc.config['library'] = synthetic_library(root/'db')
        scope = svc.state()['session_scope']
        svc.sessions()
        svc.call('set_sessions_hidden', dict(scope=scope, hidden=True, sessions=['hidden']))
        choices = svc.call('annual_options', dict(scope=scope))
        self.assertEqual(choices['years'], [2025, 2024, 2023, 2021])
        for year, expected in [(2021, 1), (2023, 1), (2024, 4), (2025, 1)]:
            report = svc.call('annual_report', dict(scope=scope, year=year, mode='personal'))
            self.assertEqual(report['total'], expected)
        pair = svc.call('annual_report', dict(scope=scope, year=2024, mode='pair', session='friend'))
        self.assertEqual((pair['sent'], pair['received'], pair['unknown']), (1, 1, 1))
        self.assertEqual(pair['days'], {'2024-01-01': 2, '2024-12-31': 1})
        self.assertEqual(pair['pair']['replySeconds'], [None, 60])
        self.assertEqual(pair['pair']['mutualDays'], 1)
        self.assertNotIn('quoted body', str(pair))


class AnnualCoverageTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = root/'db'
        self.svc = Service(Path(__file__).resolve().parents[1]/'ui', root/'state')
        self.addCleanup(self.svc.shutdown)
        self.svc.settings(dict(annual_enabled=True))
        self.svc.library = self.svc.config['library'] = fixture(self.db, count=0)
        self.scope = self.svc.state()['session_scope']

    def insert(self, uid, rows, shard=0):
        table = Wx4Data.msg_table_for(uid)
        with closing(sqlite3.connect(self.db/'message'/f'message_{shard}.db')) as db, db:
            db.execute(f'CREATE TABLE IF NOT EXISTS "{table}" AS '
                       f'SELECT * FROM "{Wx4Data.msg_table_for(SESSION)}" WHERE 0')
            db.executemany(f'INSERT INTO "{table}" VALUES (?,?,?,?,?,?,?,NULL,NULL)',
                           ((n, str(n), kind, n, sender, ts, text)
                            for n, (ts, kind, sender, text) in enumerate(rows, 1)))

    def report(self, **kwargs):
        return self.svc.call('annual_report', dict(scope=self.scope, year=2024, mode='personal') | kwargs)

    def test_unresolved_retained_history_counts_once_without_inventing_a_friend(self):
        # The same table can appear under both the current contact and an old fallback ID.
        alias = 'local-msg:' + Wx4Data.msg_table_for('friend')[4:]
        unknown = 'local-msg:' + Wx4Data.msg_table_for('no-profile')[4:]
        with closing(sqlite3.connect(self.db/'session'/'session.db')) as db, db:
            db.executemany('INSERT INTO SessionTable VALUES (?,0,0,"")', [(alias,), ('friend',)])
        self.insert('friend', [(start(2024), 1, 1, 'known')])
        self.insert(unknown, [(start(2024), 1, 999, 'retained')])
        self.insert(unknown, [(start(2024)+1, 3, 1, 'image')], shard=1)
        self.svc.library['excluded_shards'] = ['message/message_2.db']
        self.svc.sessions()
        options = self.svc.call('annual_options', dict(scope=self.scope))
        self.assertEqual([row['username'] for row in options['friends']], ['friend'])
        report = self.report()
        self.assertEqual((report['total'], report['friends'], report['groups'], report['retained']),
                         (3, 1, 0, 1))
        self.assertEqual((report['partialShards'], report['sent'], report['unknown']), (1, 2, 1))
        self.assertNotIn(unknown, str(report))
        for uid in (alias, unknown):
            with self.assertRaises(ValueError):
                self.report(mode='pair', session=uid)
        self.svc.call('set_sessions_hidden', dict(scope=self.scope, hidden=True, sessions=[alias, unknown]))
        self.assertEqual(self.report()['total'], 0)

    def test_years_filter_app_pats_but_keep_video_cards_and_cross_shard_text(self):
        pat = '<msg><appmsg><type>62</type><title>甲拍了拍乙</title><pat/></appmsg></msg>'
        video = '<msg><appmsg><type>62</type><finderFeed/></appmsg></msg>'
        self.insert('friend', [(start(2021), 49, 1, pat),
                               (start(2022), (62 << 32) | 49, 1, pat),
                               (start(2023), 49, 1, pat),
                               (start(2024), 49, 1, video)])
        self.insert('friend', [(start(2023)+2, 1, 1, 'plain')], shard=1)
        self.svc.sessions()
        options = self.svc.call('annual_options', dict(scope=self.scope))
        self.assertEqual(options['years'], [2024, 2023])
        self.assertEqual(options['friends'][0]['years'], options['years'])
        for year, total in [(2021, 0), (2022, 0), (2023, 1), (2024, 1)]:
            self.assertEqual(self.report(year=year)['total'], total)

    def test_annual_stream_matches_export_without_media_or_display_lookups(self):
        rows = [(start(2024)+k, k, 1, '<msg><img md5="test"/></msg>') for k in (3, 34, 43, 47)]
        rows.extend([(start(2024)+258, 1, 2, 'friend:\n早上好'),
                     (start(2024)+259, 1, 1, 'wxid_fixture:\n晚安'),
                     (start(2024)+260, 1, 999, 'wxid_unknown:\n早安')])
        self.insert(SESSION, rows)
        self.insert(SESSION, [(start(2024)+256, 1, 1, 'hello')], shard=1)
        with closing(sqlite3.connect(self.db/'message'/'message_1.db')) as db, db:
            db.execute("UPDATE Name2Id SET user_name = 'friend' WHERE rowid = 1")
        with closing(Archive(self.svc.library)) as archive:
            actual = list(archive.messages(SESSION, for_export=True))
        self.svc.sessions()
        with patch.object(Wx4Data, '_media_hints', side_effect=AssertionError('scanned media')), \
                patch.object(Wx4Data, '_build_msg', side_effect=AssertionError('built preview')):
            report = self.report()
        self.assertEqual(report['total'], len(actual))
        self.assertEqual(report['sent'], sum(row['is_sender'] for row in actual))
        self.assertEqual(report['characters'], sum(len(row['text']) for row in actual if row['kind'] == 'text'))
        self.assertEqual(report['words'], [dict(word='晚安', count=1)])
        self.assertEqual((report['received'], report['unknown']), (3, 0))


class AnnualTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.svc = Service(Path(__file__).resolve().parents[1]/'ui', self.root/'state')
        self.addCleanup(self.svc.shutdown)
        self.svc.call('settings', dict(annual_enabled=True))
        self.output = self.root/'exports'
        self.svc.config['export_dir'] = str(self.output)
        self.svc.library = self.svc.config['library'] = synthetic_library(self.root/'db')
        self.scope = self.svc.state()['session_scope']
        self.svc.sessions()
        self.hide('hidden')

    def hide(self, uid):
        self.svc.call('set_sessions_hidden', dict(scope=self.scope, hidden=True, sessions=[uid]))

    def report(self, **params):
        with patch.object(annual_stats, 'build_report', describe_streams):
            return self.svc.call('annual_report', dict(dict(scope=self.scope, year=2024, mode='personal'), **params))

    def poster_request(self):
        report = self.svc.call('annual_report', dict(scope=self.scope, year=2024, mode='pair', session='friend'))
        return dict(scope=self.scope, reportId=report['reportId'])

    def test_years_use_only_visible_message_metadata_and_preserve_gaps(self):
        with patch.object(Archive, 'messages', side_effect=AssertionError('read body')):
            choices = self.svc.call('annual_options', dict(scope=self.scope))
        self.assertEqual(choices, dict(years=[2025, 2024, 2023, 2021],
                         friends=[dict(username='friend', display='同事', years=[2025, 2024, 2023])]))
        # Hidden IDs may be stored as a previous snapshot's retained table alias.
        self.svc.config['hidden_sessions'][self.scope] = ['hidden', 'local-msg:'+Wx4Data.msg_table_for('friend')[4:]]
        self.svc._session_snapshot = None
        self.assertEqual(self.svc.call('annual_options', dict(scope=self.scope)),
                         dict(years=[2024, 2021], friends=[]))

    def test_scoped_streams_in_both_modes_have_east_eight_bounds_and_no_side_effects(self):
        originals = {p:p.read_bytes() for p in (self.root/'db').rglob('*.db')}
        with patch('socket.create_connection', side_effect=AssertionError('network')):
            all_chats = self.report()
            pair = self.report(mode='pair', session='friend')
        self.assertEqual(set(all_chats['chats']), {SESSION, 'friend'})
        self.assertEqual(pair, dict(mode='pair', year=2024, chats={'friend':dict(
            times=[start(2024), start(2024)+60, start(2025)-1], directions=[True, False, None], chars=5)}))
        self.assertEqual(all_chats['chats']['friend'], pair['chats']['friend'])
        self.assertFalse(self.svc.config['tasks'])
        self.assertFalse(self.output.exists())
        self.assertEqual(originals, {p:p.read_bytes() for p in (self.root/'db').rglob('*.db')})

    def test_unknown_owner_does_not_attribute_every_message_to_the_peer(self):
        self.svc.library = dict(self.svc.library, wxid='', profile={})
        self.scope = self.svc.state()['session_scope']
        rows = self.report(mode='pair', session='friend')['chats']['friend']
        self.assertEqual(rows['directions'], [None, None, None])

    def test_invalid_selection_or_scope_never_opens_a_message_stream(self):
        with patch.object(Archive, 'messages', side_effect=AssertionError('read body')):
            for uid in (None, 1, SESSION, USER, 'hidden', 'gh_publisher', 'filehelper', 'unknown'):
                with self.subTest(uid=uid), self.assertRaises(ValueError):
                    self.report(mode='pair', session=uid)
            for values in (dict(year=True), dict(year='2024'), dict(year=0), dict(year=10000),
                           dict(mode='other'), dict(scope=None), dict(scope='old'), dict(requestId='')):
                with self.subTest(values=values), self.assertRaises(ValueError):
                    self.report(**values)
            with self.assertRaises(ValueError):
                self.svc.call('annual_options', {})

    def test_demo_is_independent_of_local_data_and_excludes_file_transfer(self):
        self.scope = self.svc.demo()['session_scope']
        options = self.svc.call('annual_options', dict(scope=self.scope))
        self.assertEqual(options['years'], [2026])
        self.assertEqual([p['username'] for p in options['friends']], ['demo_lin', 'demo_chen'])
        pair = self.report(mode='pair', year=2026, session='demo_lin')
        self.assertEqual(len(pair['chats']['demo_lin']['times']), 9)
        self.assertNotIn('demo_file', self.report(year=2026)['chats'])

    def test_disabled_reports_cannot_read_or_save(self):
        self.svc.call('settings', dict(annual_enabled=False))
        with patch.object(self.svc, 'read_archive', side_effect=AssertionError('opened archive')):
            for action in ('annual_options', 'annual_report', 'annual_save'):
                with self.subTest(action=action), self.assertRaisesRegex(ValueError, '启用'):
                    self.svc.call(action, dict(scope=self.scope, year=2024, mode='pair', session='friend'))

    def test_disable_then_reenable_does_not_revive_in_progress_poster(self):
        def interrupt(_):
            self.svc.settings(dict(annual_enabled=False))
            self.svc.settings(dict(annual_enabled=True))
            return b'unused'

        with patch.object(annual, '_poster', interrupt), self.assertRaisesRegex(ValueError, '关闭'):
            self.svc.call('annual_save', self.poster_request())
        self.assertFalse(self.output.exists())

    def test_background_read_checks_cancel_id_parallelism_and_releases_archive(self):
        original = Archive.messages
        entered, proceed = threading.Event(), threading.Event()

        def pause(*args, **kwargs):
            entered.set()
            self.assertTrue(proceed.wait(5))
            yield from original(*args, **kwargs)

        with patch.object(Archive, 'messages', pause), ThreadPoolExecutor(max_workers=1) as pool:
            reading = pool.submit(self.report, requestId='first')
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaisesRegex(ValueError, '正在读取'):
                    self.report(requestId='second')
                self.assertFalse(self.svc.call('annual_cancel', dict(requestId='old'))['cancelled'])
                self.assertTrue(self.svc.call('annual_cancel', dict(requestId='first'))['cancelled'])
            finally:
                proceed.set()
            with self.assertRaisesRegex(ValueError, '已取消'):
                reading.result(timeout=5)
        self.assertEqual(self.svc._cache_readers, 0)
        self.assertTrue(self.report()['chats'])
        with patch.object(annual, 'READ_TIMEOUT', 0), self.assertRaisesRegex(ValueError, '超时'):
            self.report()

    def test_no_result_if_hidden_account_snapshot_or_enabled_changes_during_read(self):
        original = Archive.messages

        def interrupt(*args, **kwargs):
            yield from original(*args, **kwargs)
            change()

        for change, reason in (
            (lambda:self.hide('friend'), '隐藏'),
            (self.svc._invalidate_connections, '快照'),
            (lambda:self.svc.call('settings', dict(annual_enabled=False)), '已取消'),
        ):
            with self.subTest(reason=reason), patch.object(Archive, 'messages', interrupt):
                with self.assertRaisesRegex(ValueError, reason):
                    self.report(mode='pair', session='friend')
            if reason == '隐藏':
                self.svc.call('set_sessions_hidden', dict(scope=self.scope, hidden=False, sessions=['friend']))
        self.svc.call('settings', dict(annual_enabled=True))
        change = self.svc.demo
        with patch.object(Archive, 'messages', interrupt), self.assertRaisesRegex(ValueError, '快照'):
            self.report(mode='pair', session='friend')
        with self.assertRaisesRegex(ValueError, '账号'):
            self.report()

    def test_save_strips_metadata_and_never_overwrites_or_accepts_paths(self):
        payload = dict(self.poster_request(), png=poster(), path='ignore.png', display='ignore')
        first = self.svc.call('annual_save', payload)
        target = self.output/first['name']
        self.assertEqual(first, {'name':'2024年双人年报 - 同事.png'})
        self.assertNotIn(b'synthetic-metadata', target.read_bytes())
        with Image.open(target) as image:
            self.assertEqual((image.size, image.mode, image.getpixel((0, 0))),
                             ((1080, 1440), 'RGB', (255, 255, 255)))
        target.write_bytes(b'keep')
        second = self.svc.call('annual_save', payload)
        self.assertEqual(second['name'], '2024年双人年报 - 同事 (2).png')
        self.assertEqual(target.read_bytes(), b'keep')
        self.assertTrue((self.output/second['name']).is_file())
        latest, previous = self.svc.state()['tasks']
        self.assertEqual((latest['title'], previous['title']), (second['name'], first['name']))
        self.assertEqual((latest['category'], latest['format'], latest['count']), ('annual', 'png', 1))
        self.assertEqual(self.svc.task_file(latest['id']), (self.output/second['name']).resolve())
        self.assertEqual(self.svc.task_file(previous['id']), target.resolve())

    def test_reject_invalid_or_stale_posters_and_keep_bridge_limits(self):
        payload = self.poster_request()
        for invalid in ('file:///no', annual.POSTER_PREFIX+'??', poster((1, 1)),
                        'a' * (annual.MAX_POSTER_URL + 1)):
            with self.assertRaises(ValueError):
                self.svc.call('annual_save', dict(payload, png=invalid))
        with self.assertRaisesRegex(ValueError, '账号'):
            self.svc.call('annual_save', dict(payload, scope='stale', png=poster()))
        self.assertFalse(self.output.exists())
        self.poster_request()
        with self.assertRaisesRegex(ValueError, '失效'):
            self.svc.call('annual_save', dict(payload, png=poster()))
        check_request_size('annual_save', dict(payload, png='x' * 150000))
        for action, fields in [('annual_report', dict(png='a' * 150000)),
                               ('annual_save', dict(png='x', extra='a' * 150000)),
                               ('annual_save', dict(png='x' * (annual.MAX_POSTER_URL + 1)))]:
            with self.subTest(action=action), self.assertRaises(ValueError):
                check_request_size(action, fields)
