"""Offline tests using synthetic sessions only."""
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from core import annual_stats


def stamp(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=timezone(timedelta(hours=8))).timestamp())


START = stamp('2024-01-01')
END = stamp('2025-01-01')


def message(timestamp, mine=True, text='', kind='text'):
    return dict(create_time=timestamp, is_sender=mine, kind=kind, text=text)


def session(name, messages, group=False):
    return dict(username=name, display='朋友' + name, is_group=group), iter(messages)


def pair(messages):
    return annual_stats.build_report(2024, [session('A', messages)], 'pair')


def counts(items):
    return {item['word']: item['count'] for item in items}


class AnnualReportTests(unittest.TestCase):
    def test_personal_boundaries_and_streak_across_sessions(self):
        report = annual_stats.build_report(2024, [
            session('A', [
                message(None), message(START-1),
                message(stamp('2024-02-28 23:59:59'), False, '早上好'),
                message(stamp('2024-03-01 06:00'), True, '  谢谢  '),
                message(stamp('2024-03-01 06:00'), True, '图片内容', 'image'),
                message(END-1, None, '谢谢'),
                message(END),
            ]),
            session('B', [
                message(START, False, '知道了', 'quote'),
                message(stamp('2024-02-29 05:59'), True, '谢谢', 'quote'),
                message(stamp('2024-02-29 06:01'), None, '未识别卡片', 'new_type'),
                message(stamp('2024-12-20'), True, '早上好', 'system'),
            ], group=True),
            session('C', []),
            session('D', [message(END)], group=True),
        ], 'personal')
        self.assertEqual((report['mode'], report['year']), ('personal', 2024))
        self.assertIsNone(report['pair'])
        self.assertEqual((report['friends'], report['groups']), (1, 1))
        self.assertEqual((report['total'], report['sent'], report['received'], report['unknown']),
                         (7, 3, 2, 2))
        self.assertEqual((report['characters'], report['night']), (12, 2))
        self.assertEqual((report['first'], report['last']), ('2024-01-01 00:00', '2024-12-31 23:59'))
        self.assertEqual(report['activeDays'], 5)
        self.assertEqual(report['peak'], dict(date='2024-02-29', count=2))
        self.assertEqual(report['streak'], dict(days=3, start='2024-02-28', end='2024-03-01'))
        self.assertEqual(report['months'], [1, 3, 2] + [0] * 8 + [1])
        self.assertEqual(report['hours'], [1, 0, 0, 0, 0, 1, 3] + [0] * 16 + [2])
        self.assertEqual(report['weekdays'], [1, 1, 1, 2, 2, 0, 0])
        self.assertEqual(report['heatmap'][0][0], 1)
        self.assertEqual(report['heatmap'][4][6], 2)
        self.assertEqual(list(report['days'].values()), [1, 1, 2, 2, 1])
        self.assertEqual({t['label']: t['count'] for t in report['types']},
                         {'文字': 3, '图片': 1, '引用回复': 2, '其他': 1})
        self.assertEqual(report['topFriends'],
                         [dict(username='A', name='朋友A', count=4, days=3, sent=2)])
        self.assertEqual(report['topGroups'],
                         [dict(username='B', name='朋友B', count=3, days=2, sent=1)])
        self.assertIsNone(report['monthlyFriends'][0])
        self.assertEqual(report['monthlyFriends'][1], dict(username='A', name='朋友A', count=1))
        self.assertEqual(counts(report['words']), {'谢谢': 2})

    def test_pair_turns_unknown_and_cross_midnight(self):
        report = pair([
            message(START, True, '你好'),
            message(START+10, True, '谢谢'),
            message(START+11, False, '谢谢'),
            message(START+1811, True, '我爱你'),
            message(START+3612, False, '好的'),
            message(START+86395, False, '好的'),
            message(START+86400, True, '好的'),
            message(START+86402, False, '你好'),
            message(START+86402, None, '微信'),
            message(START+86410, True, '你好'),
            message(START+2*86400, None, '早上好'),
            message(START+2*86401, False, '谢谢'),
        ])
        p = report['pair']
        self.assertEqual(p['replySeconds'], [902.5, 1.5])
        self.assertEqual(p['initiated'], [2, 0])
        self.assertEqual(p['mutualDays'], 2)
        self.assertEqual([sum(side) for side in p['hours']], [5, 5])
        self.assertEqual(p['hours'][1][23], 1)
        self.assertEqual(p['characters'], [11, 10])
        self.assertEqual(report['characters'], 26)
        self.assertEqual(counts(report['words']), {'你好': 3, '谢谢': 3, '好的': 3})
        self.assertEqual(counts(p['words'][0]), {'你好': 2, '谢谢': 1, '我爱你': 1, '好的': 1})
        self.assertEqual(counts(p['words'][1]), {'谢谢': 2, '好的': 2, '你好': 1})
        self.assertEqual(report['fastFriends'], [None, None])

    def test_expression_lists_do_not_return_arbitrary_message_content(self):
        report = pair([
            message(START, False, '加油[加油]😂👍🏻'),
            message(START, True, '  [加油]😂😂👍🏿 [微笑]  '),
            message(START, True, 'https://example.org/晚安?token=1234567890 a@秘密.com www.example.com/加油'),
            message(START, True, '明文姓名 账号9393939374928 abcdefghijklmnopqrstuvwxyz'),
            message(START, True, '早上好[微笑]', 'file'),
            message(START, True, '[引用消息]', 'quote'),
            message(START, True, '早上好', 'quote'),
        ])
        p = report['pair']
        self.assertEqual(p['replySeconds'], [0, None])
        self.assertEqual(p['initiated'], [0, 1])
        self.assertEqual(counts(report['emojis']), {'[加油]': 2, '😂': 3, '👍': 2})
        self.assertEqual(counts(p['emojis'][0]), {'[加油]': 1, '😂': 2, '👍': 1, '[微笑]': 1})
        self.assertEqual(counts(p['words'][0]), {'早上好': 1})
        self.assertEqual(counts(p['words'][1]), {'加油': 1})
        self.assertEqual(report['words'], [])
        output = json.dumps(report, ensure_ascii=False, allow_nan=False)
        for token in ['明文姓名', '晚安', '1234567890', '9393939374928', 'example', '秘密', 'abcdefgh']:
            self.assertNotIn(token, output)

    def test_rankings_thresholds_top_ten_and_streaming(self):
        consumed = []

        def alternating(label, n, self_delay, other_delay):
            second = START
            yield message(second, False)
            for _ in range(n):
                second += self_delay
                yield message(second)
                second += other_delay
                yield message(second, False)
            consumed.append(label)

        def sessions():
            for i in range(12):
                yield session(str(i), alternating(i, i, i, 12-i))
                self.assertEqual(consumed[-1], i)
            yield session('group', alternating('group', 20, 0, 0), group=True)

        report = annual_stats.build_report(2024, sessions(), 'personal')
        self.assertEqual(report['friends'], 12)
        self.assertEqual([r['username'] for r in report['topFriends']], list(map(str, range(11, 1, -1))))
        self.assertEqual(report['monthlyFriends'], [dict(name='朋友11', username='11', count=23)] + [None]*11)
        self.assertEqual(report['fastFriends'], [
            dict(name='朋友5', username='5', seconds=5, samples=5),
            dict(name='朋友11', username='11', seconds=1, samples=11),
        ])

    def test_personal_bonds_track_four_different_friendships(self):
        july = stamp('2024-07-01')
        sessions = [
            session('A', (message(START + day*86400) for day in range(0, 12, 2))),
            session('B', (message(START + day*86400, mine)
                          for day in (1, 2, 5) for mine in (True, None, False, False))),
            session('C', (message(stamp('2024-02-27') + day*86400)
                          for day in (0, 1, 1, 2, 3, 6))),
            session('D', [message(july-1)]*20 + [message(july)]*5),
            session('E', [message(july-1)]*25 + [message(july)]*14),
            session('group', (message(START + day*86400, mine)
                              for day in range(20) for mine in (True, False)), group=True),
        ]
        with patch.object(annual_stats, 'time', return_value=END):
            bonds = annual_stats.build_report(2024, sessions, 'personal')['bonds']
        self.assertEqual(bonds, dict(
            longest=dict(username='A', name='朋友A', days=6),
            mutual=dict(username='B', name='朋友B', days=3),
            streak=dict(username='C', name='朋友C', days=4),
            quieter=dict(username='D', name='朋友D', before=20, after=5),
        ))

    def test_no_false_decline_in_incomplete_year_or_unchanged_counts(self):
        with patch.object(annual_stats, 'time', return_value=END-1):
            bonds = annual_stats.build_report(2024, [session('A', [message(START)]*20)], 'personal')['bonds']
        self.assertIsNone(bonds['quieter'])
        self.assertIsNone(bonds['mutual'])
        self.assertEqual(bonds['streak']['days'], 1)
        with patch.object(annual_stats, 'time', return_value=END):
            stable = session('A', [message(START), message(END-1)])
            self.assertIsNone(annual_stats.build_report(2024, [stable], 'personal')['bonds']['quieter'])
        no_bonds = dict(longest=None, mutual=None, streak=None, quieter=None)
        self.assertEqual(annual_stats.build_report(2024, [], 'personal')['bonds'], no_bonds)
        self.assertEqual(pair([message(START)])['bonds'], no_bonds)

    def test_unresolved_chats_never_rank_as_a_person_or_group(self):
        retained = dict(display='本地会话', username='test', is_group=False, retained=True)
        rows = [message(START+i, False, '', kind) for i, kind in enumerate(('appmsg', 'announce', 'live'))]
        report = annual_stats.build_report(2024, [(retained, rows)], 'personal')
        self.assertEqual((report['retained'], report['total']), (1, 3))
        self.assertEqual([entry['label'] for entry in report['types']], ['应用消息', '群公告', '视频号与直播'])
        for key in ('topFriends', 'topGroups', 'fastFriends', 'monthlyFriends'):
            self.assertFalse(any(report[key]))
        with self.assertRaises(ValueError):
            annual_stats.build_report(2024, [(retained, rows)], 'pair')

    def test_empty_and_invalid_pair(self):
        report = pair([])
        self.assertEqual((report['first'], report['last'], report['activeDays']), ('', '', 0))
        self.assertEqual(report['peak'], dict(date='', count=0))
        self.assertEqual(report['streak'], dict(days=0, start='', end=''))
        self.assertEqual(report['pair']['replySeconds'], [None, None])
        self.assertEqual(report['heatmap'], [[0]*24]*7)
        for sessions in [[session('group', [], True)], [session('a', []), session('b', [])]]:
            with self.assertRaises(ValueError):
                annual_stats.build_report(2024, sessions, 'pair')


if __name__ == '__main__':
    unittest.main()
