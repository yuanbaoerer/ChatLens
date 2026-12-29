"""Moect annual report. Consume each chronological session once, without keeping messages."""
import re
from calendar import isleap
from collections import Counter
from datetime import date, timedelta
from time import time


_DAY = 86400
_UTC8 = 8 * 3600
_REPLY_LIMIT = 30 * 60
_TOP = 10
_KINDS = {
    'text': '文字', 'quote': '引用回复', 'emoji': '表情包', 'image': '图片',
    'voice': '语音', 'video': '视频', 'voip': '通话', 'file': '文件',
    'link': '链接', 'miniprogram': '小程序', 'chatrecord': '聊天记录',
    'location': '位置', 'card': '名片', 'transfer': '转账', 'hongbao': '红包',
    'live': '视频号与直播', 'announce': '群公告', 'appmsg': '应用消息',
}

# The only strings eligible for expression lists are these local vocabulary
# entries. Never retain a fragment of an arbitrary message, identifier or URL.
_WORDS = """
你好 您好 早上好 早安 早呀 晚安 午安 好梦 晚安啦 晚上好 下午好 中午好
在吗 在嘛 在干嘛 干嘛呢 还在吗 睡了吗 起床 睡觉 睡不着 醒了 休息 记得
辛苦 辛苦了 谢谢 感谢 多谢 不客气 没关系 没事 没问题 不好意思 对不起 抱歉
不用谢 不用啦 不用 好的 好呀 好啊 好哒 好吧 好嘞 好啦 好了 好好好 行吧
收到 明白 知道了 我知道 了解 可以 可以呀 可以的 没有 是的 真的 真的嘛 真的假的
当然 确实 没错 对的 就是 就是说 有道理 肯定 必须 应该 可能 也许 大概
感觉 觉得 以为 好像 希望 需要 想要 怎么样 为什么 怎么办 怎么了 什么情况
怎么回事 什么时候 什么意思 哪个 哪里 在哪 有空 方便 有时间 等等 等一下 等会
一会儿 一会 马上 稍等 不急 别急 慢慢来 快点 回头 回来 出发 到了 到家
路上 路上小心 注意安全 小心 安全 先走了 拜拜 再见 回见 明天见 下次见
想你 想你了 好想你 爱你 我爱你 喜欢 抱抱 亲亲 么么哒 加油 棒棒哒 鼓掌
开心 不开心 高兴 快乐 幸福 幸运 恭喜 祝福 生日快乐 新年快乐 节日快乐
平安 喜乐 美好 顺利 温柔 浪漫 惊喜 期待 见面 约会 好久不见 陪你 一起
难过 伤心 生气 累了 好累 困了 好困 饿了 好饿 好忙 无聊 无语 尴尬 可惜
可爱 好看 漂亮 好帅 厉害 太棒了 优秀 太好了 不错 非常好 好耶 绝了 太强了
哈哈 嘿嘿 嘻嘻 呵呵 哇哦 哎呀 哎哟 天哪 我的天 笑死 笑死我了 搞笑 好笑
有意思 有趣 太难了 崩溃 救命 离谱 牛啊 牛逼 服了 震惊 懂了 支持 安排
嗯嗯 啊啊 哦哦 好的呀 哇塞 我也 不知道 没想到 没办法 随便 算了 反正
今天 明天 昨天 后天 现在 刚刚 刚才 晚点 以后 下次 最近 以前 之前 之后
上午 中午 下午 晚上 早上 凌晨 今晚 明早 周末 下周 放假 假期 春节 过年
吃饭 吃了吗 吃什么 吃的 早餐 早饭 午饭 晚饭 晚餐 夜宵 外卖 好吃 美食 喝水
奶茶 咖啡 蛋糕 火锅 烧烤 水果 甜品 餐厅 做饭 睡醒 午休 早睡 熬夜 睡啦
回家 家里 上班 下班 加班 工作 开会 放学 上课 下课 写作业 学习 复习 考试
学校 公司 办公室 项目 文件 下载 发我 发给你 看看 试试 视频 照片 图片 消息
手机 电脑 网络 微信 电话 打电话 语音 拍照 分享 链接 游戏 音乐 唱歌 电影
朋友 同学 老师 同事 老板 爸爸 妈妈 孩子 家人 宝贝 宝宝 老公 老婆 亲爱的
小朋友 生日 礼物 红包 买了 买东西 快递 多少钱 地址 时间 地点 位置 出门
天气 下雨 下雪 好冷 好热 衣服 保暖 注意身体 身体 健康 感冒 医院 运动 健身
跑步 散步 打球 旅游 旅行 出去 玩儿 逛街 公园 风景 酒店 机票 高铁 飞机 地铁
打车 开车 停车 车站 堵车 出差 回去 过去 过来 这边 那边 帮忙 帮我 麻烦
日出 日落 朝霞 晚霞 夕阳 月亮 星星 天空 太阳 阳光 雨天 雪景 彩虹 落叶
走走 散心 爬山 山顶 海边 海鲜 沙滩 城市 露营 野餐 海洋 日常 收藏
地图 路线 行程 计划 车票 机场 到站 集合 出行 相机 自拍
音乐会 演唱会 门票 排队 预约 订票 漫画 动画 动漫 小说 看书 读书 书单
笔记 功课 试卷 论文 作业 上学 图书馆 教室 课程 毕业 成绩
面试 招聘 报名 会议 日程 通知 材料 整理 确认 检查 查看 完成
软件 更新 版本 安装 打开 关闭 登录 退出 网页 页面 设计 资料 文档
邮箱 收到啦 发给我 传给你 看到了 收到了 准备 准备好 没时间 没空 忘了
感动 暖心 勇敢 心情 别担心 别生气 放心 关心 想念 陪伴 约好 礼貌
不喜欢 不可以 不想 不好 不会 不行 没事儿 还好 还行 好像是 就这样
宠物 猫猫 狗狗 小猫 小狗 可可爱爱 美丽 好听 有空吗 好久 早起
刷牙 洗脸 洗澡 洗衣服 做菜 晒太阳 晒衣服 超市 冰淇淋 面包 饮料
周一 周二 周三 周四 周五 周六 周日 星期一 星期二 星期三 星期四 星期五 星期六 星期天
""".split()

_FACES = """
微笑 撇嘴 色 发呆 得意 流泪 害羞 闭嘴 睡 大哭 尴尬 发怒 调皮 呲牙 惊讶 难过
囧 抓狂 吐 偷笑 愉快 白眼 傲慢 困 惊恐 流汗 憨笑 悠闲 奋斗 咒骂 疑问 嘘 晕
衰 骷髅 敲打 再见 擦汗 抠鼻 鼓掌 坏笑 右哼哼 左哼哼 哈欠 鄙视 委屈 快哭了
阴险 亲亲 可怜 笑脸 生病 脸红 破涕为笑 恐惧 失望 无语 嘿哈 捂脸 奸笑 机智
皱眉 耶 吃瓜 加油 汗 天啊 Emm 社会社会 旺柴 好的 哇 打脸 翻白眼 666 让我看看
叹气 苦涩 裂开 嘴唇 爱心 心碎 拥抱 强 弱 握手 胜利 抱拳 勾引 拳头 OK 合十
啤酒 咖啡 蛋糕 玫瑰 凋谢 菜刀 炸弹 便便 月亮 太阳 庆祝 礼物 红包 发 发抖
跳跳 转圈 烟花 爆竹 福 让我康康 恶魔 狗头 爱心眼
""".split()


def _choices(words):
    return '|'.join(map(re.escape, sorted(set(words), key=lambda w: (-len(w), w))))


# Longest phrase wins at each position. Consume a complete sticker or joined
# pictograph so e.g. [加油] is not also counted as the word 加油.
_SYMBOL = r'[\U0001f300-\U0001faff\u2600-\u27bf]'
_DECORATIONS = r'[\ufe0e\ufe0f]?[\U0001f3fb-\U0001f3ff]?'
_INITIALS = ''.join(sorted({word[0] for word in _WORDS}))
_EXPRESSION = re.compile(
    r'(?P<face>\[(?:' + _choices(_FACES) + r')\])'
    r'|(?P<symbol>' + _SYMBOL + ')' + _DECORATIONS +
    r'(?:\u200d' + _SYMBOL + _DECORATIONS + r')*'
    r'|(?=[' + _INITIALS + '])(?P<word>' + _choices(_WORDS) + ')'
)
_LINK_OR_MAIL = re.compile(r'(?i:https?://|www\.)\S*|(?<!\S)\S*@\S*')


def _expressions(text, words, emojis):
    if '@' in text or '://' in text or 'www.' in text.lower():
        text = _LINK_OR_MAIL.sub(' ', text)
    for match in _EXPRESSION.finditer(text):
        if match.lastgroup == 'word':
            words[match[0]] += 1
        else:
            # Normalize skin tones and joined sequences to a bounded base set.
            emojis[match['face'] or match['symbol']] += 1


def _frequent(counts, other=None):
    if other is not None:
        counts = Counter({word: n + other[word] for word, n in counts.items() if other[word]})
    return [dict(word=word, count=n) for word, n in counts.most_common(_TOP)]


def _median(histogram):
    n = sum(histogram.values())
    if not n:
        return None
    middle = (n - 1) // 2, n // 2
    total = value = 0
    for seconds, count in sorted(histogram.items()):
        for rank in middle:
            if total <= rank < total + count:
                value += seconds
        total += count
        if total > middle[1]:
            return value / 2


class _Pair:
    def __init__(self):
        self.initiated = [0, 0]
        self.hours = [[0] * 24, [0] * 24]
        self.replies = [Counter(), Counter()]
        self.previous_day = self.previous_sender = self.previous_time = None
        self.today = set()
        self.mutual_days = 0

    def add(self, day, hour, timestamp, sender):
        if day != self.previous_day:
            self.today.clear()
            if sender is not None:
                self.initiated[sender] += 1
        if sender is not None:
            self.hours[sender][hour] += 1
            if sender not in self.today and self.today:
                self.mutual_days += 1
            self.today.add(sender)
            if self.previous_sender is not None and self.previous_sender != sender:
                gap = timestamp - self.previous_time
                if 0 <= gap <= _REPLY_LIMIT:
                    self.replies[sender][gap] += 1
        self.previous_sender = sender
        self.previous_day = day
        self.previous_time = timestamp

    def result(self, words, emojis, characters):
        return dict(initiated=self.initiated, mutualDays=self.mutual_days, hours=self.hours,
                    replySeconds=[_median(hist) for hist in self.replies],
                    characters=characters[:2], words=[_frequent(c) for c in words],
                    emojis=[_frequent(c) for c in emojis])


def _rank_friends(friend, monthly, replies, monthly_friends, fast_friends):
    for month, count in enumerate(monthly):
        top = monthly_friends[month]
        if count and (top is None or count > top['count']):
            monthly_friends[month] = dict(friend, count=count)
    for sender, histogram in enumerate(replies):
        samples = sum(histogram.values())
        if samples < 5:
            continue
        seconds = _median(histogram)
        top = fast_friends[sender]
        if top is None or (seconds, -samples) < (top['seconds'], -top['samples']):
            fast_friends[sender] = dict(friend, seconds=seconds, samples=samples)


def _rank_bonds(bonds, friend, active, mutual, streak, monthly, finished):
    for key, days in (('longest', active), ('mutual', mutual), ('streak', streak)):
        top = bonds[key]
        if days and (top is None or days > top['days']):
            bonds[key] = dict(friend, days=days)
    # Only compare January–June with July–December after the UTC+8 year ends.
    if finished:
        before, after = sum(monthly[:6]), sum(monthly[6:])
        top = bonds['quieter']
        if before - after > (top['before'] - top['after'] if top else 0):
            bonds['quieter'] = dict(friend, before=before, after=after)


def _calendar(dates, counts):
    peak = dict(date='', count=0)
    streak = dict(start='', end='', days=0)
    days = {}
    run = 0
    for i, count in enumerate(counts):
        if not count:
            run = 0
            continue
        day = dates[i].isoformat()
        days[day] = count
        run += 1
        if run > streak['days']:
            streak = dict(start=dates[i-run+1].isoformat(), end=day, days=run)
        if count > peak['count']:
            peak = dict(date=day, count=count)
    return days, streak, peak


def build_report(year, sessions, mode):
    """Consume (session, ascending message iterator) pairs for one UTC+8 year.

    Directional arrays use [owner, friend]. Unknown senders count towards
    totals, but neither start a conversation for somebody nor bridge a reply.
    """
    if mode not in ('personal', 'pair'):
        raise ValueError('未知年报类型')
    first_day = date(year, 1, 1)
    dates = [first_day + timedelta(days=d) for d in range(365 + isleap(year))]
    start = (first_day - date(1970, 1, 1)).days * _DAY - _UTC8
    end = start + len(dates) * _DAY
    finished = end <= time()

    def formatted(timestamp):
        if timestamp is None:
            return ''
        index, seconds = divmod(timestamp - start, _DAY)
        return f'{dates[index].isoformat()} {seconds//3600:02}:{seconds//60%60:02}'

    daily = [0] * len(dates)
    heatmap = [[0] * 24 for _ in range(7)]
    kinds = Counter()
    directions = [0, 0, 0]  # sent, received, unknown
    characters = [0, 0, 0]
    words = [Counter(), Counter()]
    emojis = [Counter(), Counter()]
    first = last = None
    friends = groups = retained = 0
    top_friends, top_groups = [], []
    monthly_friends, fast_friends = [None] * 12, [None, None]
    bonds = dict(longest=None, mutual=None, streak=None, quieter=None)
    pair = _Pair() if mode == 'pair' else None

    for index, (session, messages) in enumerate(sessions):
        group = session['is_group']
        unresolved = session.get('retained', False)
        if pair and (index or group or unresolved):
            raise ValueError('双人年报仅支持单个私聊会话')
        dialog = None if group or unresolved else pair or _Pair()
        count = sent = active = run = best_run = 0
        monthly = [0] * 12
        previous_day = None

        for row in messages:
            timestamp, kind = row['create_time'], row['kind']
            if type(timestamp) is not int or not start <= timestamp < end or kind == 'system':
                continue
            if first is None or timestamp < first:
                first = timestamp
            if last is None or timestamp > last:
                last = timestamp
            day, seconds = divmod(timestamp - start, _DAY)
            hour = seconds // 3600
            if day != previous_day:
                active += 1
                run = run + 1 if previous_day == day - 1 else 1
                best_run = max(run, best_run)
                previous_day = day
            count += 1
            daily[day] += 1
            monthly[dates[day].month-1] += 1
            heatmap[dates[day].weekday()][hour] += 1
            kinds[_KINDS.get(kind, '其他')] += 1
            outgoing = row.get('is_sender')
            sender = 0 if outgoing is True else 1 if outgoing is False else None
            directions[sender if sender is not None else 2] += 1
            if sender == 0:
                sent += 1
            if dialog:
                dialog.add(day, hour, timestamp, sender)
            if kind in ('text', 'quote'):
                text = (row.get('text') or '').strip()
                if not text or (kind == 'quote' and text in ('[引用回复]', '[引用消息]')):
                    continue
                characters[sender if sender is not None else 2] += len(text)
                if sender == 0 or (pair and sender == 1):
                    _expressions(text, words[sender], emojis[sender])

        if not count:
            continue
        if unresolved:
            retained += 1
            continue
        label = dict(name=session['display'], username=session['username'])
        if group:
            groups += 1
            top = top_groups
        else:
            friends += 1
            top = top_friends
            _rank_friends(label, monthly, dialog.replies, monthly_friends, fast_friends)
            if not pair:
                _rank_bonds(bonds, label, active, dialog.mutual_days, best_run, monthly, finished)
        top.append(dict(label, count=count, sent=sent, days=active))
        top.sort(key=lambda item: item['count'], reverse=True)
        del top[_TOP:]

    days, streak, peak = _calendar(dates, daily)
    months = [0] * 12
    for when, n in zip(dates, daily):
        months[when.month-1] += n
    hours = [sum(column) for column in zip(*heatmap)]
    return dict(
        year=year, mode=mode, total=sum(directions), sent=directions[0], received=directions[1],
        unknown=directions[2], characters=sum(characters), night=sum(hours[:6]),
        first=formatted(first), last=formatted(last), activeDays=len(days),
        days=days, streak=streak, peak=peak, months=months, hours=hours,
        weekdays=list(map(sum, heatmap)), heatmap=heatmap,
        types=[dict(label=label, count=n) for label, n in kinds.most_common()],
        friends=friends, groups=groups, retained=retained, topFriends=top_friends, topGroups=top_groups,
        monthlyFriends=monthly_friends, fastFriends=fast_friends, bonds=bonds,
        words=_frequent(words[0], words[1] if pair else None),
        emojis=_frequent(emojis[0], emojis[1] if pair else None),
        pair=pair.result(words, emojis, characters) if pair else None,
    )
