"""玩法中心（play）：签到、积分、商店、任务与小游戏。

所有命令都是「消息以触发词开头」的本地规则（与点歌 / 好感度一致），命中后
由本模块消费，不会交给聊天大模型。数据存在 ``play.db``（SQLite，WAL）。

包含的玩法：

1. 每日签到   /签到      积分 + 连签加成（可被翻倍卡翻倍），同时触发好感度签到
2. 积分查询   /积分      余额 / 等级 / 本群排名 / 连签 / 卡券
3. 个人资料   /我的      积分 + 好感度 + 称号一览
4. 每日任务   /任务 / /领取   签到、群聊、使用玩法三条任务
5. 积分商店   /商店 / /购买 补签卡|翻倍卡|称号 名称
6. 补签卡     /补签      补回昨天漏签，连签不断
7. 翻倍卡     /翻倍卡    下一次签到积分 ×2
8. 今日运势   /运势      每日固定签文 + 小额积分
9. 排行榜     /排行榜    积分榜（也支持 /排行榜 连签 、 /排行榜 好感）
10. 猜拳      /猜拳 石头|剪刀|布   押注积分
11. 骰子      /骰子      掷出 6 得奖励
12. 群红包    /红包 总积分 个数 / /抢红包
13. 每日答题  /答题 / /答案 选项
14. 每日抽奖  /抽奖      权重抽积分，小概率爆大奖
15. 称号系统  /称号 / /称号 名称
16. 玩法帮助  /玩法 或 /帮助
"""
from __future__ import annotations

import hashlib
import os
import random
import re
import sqlite3
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import BASE_DIR, PlayConfig

PLAY_DB_FILE = os.path.join(BASE_DIR, 'play.db')


# ----------------------------------------------------------------------
# 小工具
# ----------------------------------------------------------------------
def _day(offset: int = 0) -> str:
    return time.strftime('%Y-%m-%d', time.localtime(time.time() + offset * 86400))


def _now_str() -> str:
    return time.strftime('%Y-%m-%d %H:%M:%S')


def _after_trigger(content: str, trigger: str) -> Optional[str]:
    """内容以触发词开头时返回触发词之后的文本，否则 None。"""
    t = (trigger or '').strip()
    if not t:
        return None
    m = re.match(r'^\s*' + re.escape(t), content or '', re.IGNORECASE)
    if not m:
        return None
    return (content or '')[m.end():].strip()


LEVELS: Tuple[int, ...] = (0, 50, 120, 250, 500, 900, 1500, 2500, 4000, 6000)
LEVEL_TITLES: Tuple[str, ...] = (
    '新面孔', '群聊新人', '活跃群友', '话痨', '群宠',
    '群星', '常客', '传说', '传奇', '群之主',
)


def level_of(points: int) -> Tuple[int, str]:
    """积分 → (等级, 称号)。"""
    lv = 1
    for i, floor in enumerate(LEVELS):
        if int(points) >= floor:
            lv = i + 1
    lv = min(lv, len(LEVEL_TITLES))
    return lv, LEVEL_TITLES[lv - 1]


FORTUNE_LEVELS: Tuple[Tuple[str, str], ...] = (
    ('大吉', '★★★★★'), ('中吉', '★★★★☆'), ('小吉', '★★★☆☆'),
    ('吉', '★★★☆☆'), ('末吉', '★★☆☆☆'), ('凶', '★☆☆☆☆'),
)
FORTUNE_COLORS = ('红色', '橙色', '黄色', '绿色', '青色', '蓝色', '紫色', '白色')
FORTUNE_ITEMS = ('一杯热奶茶', '一首好歌', '一次早睡', '一把钥匙',
                 '一本书', '一次散步', '一块蛋糕', '一场好梦')
FORTUNE_DO = ('写代码', '听歌', '和朋友聊天', '早点睡觉',
              '打游戏', '出门晒太阳', '整理房间', '喝热水')
FORTUNE_DONT = ('熬夜', '冲动消费', '拖延', '和人生气',
                '吃太辣', '久坐不动', '忘记备份', '空腹喝咖啡')

#: 内置题库：{"q": 题干, "options": [...], "a": 正确选项下标}
QUIZ_BANK: Tuple[Dict[str, Any], ...] = (
    {'q': 'Minecraft 里哪种生物是敌对生物？', 'options': ['牛', '苦力怕', '羊', '村民'], 'a': 1},
    {'q': 'Minecraft 里钻石镐默认可以挖哪种方块？', 'options': ['黑曜石', '基岩', '石头', '屏障'], 'a': 2},
    {'q': 'Minecraft 中末影珍珠的作用是？', 'options': ['传送', '治疗', '发光', '驯服'], 'a': 0},
    {'q': 'Minecraft 下界合金装备需要在哪张工作台合成？', 'options': ['工作台', '锻造台', '熔炉', '织布机'], 'a': 1},
    {'q': 'Python 中哪个关键字用来定义函数？', 'options': ['func', 'def', 'function', 'lambda'], 'a': 1},
    {'q': 'HTTP 状态码 404 表示？', 'options': ['服务器成功', '未找到资源', '无权限', '服务器错误'], 'a': 1},
    {'q': '1 GB 等于多少 MB？', 'options': ['100', '1024', '1000', '2048'], 'a': 1},
    {'q': '太阳系中体积最大的行星是？', 'options': ['地球', '火星', '木星', '土星'], 'a': 2},
    {'q': '二十四节气中排在第一位的是？', 'options': ['春分', '立春', '雨水', '惊蛰'], 'a': 1},
    {'q': '《红楼梦》的作者是？', 'options': ['曹雪芹', '罗贯中', '施耐庵', '吴承恩'], 'a': 0},
    {'q': '音乐中 1 个八度有几个半音？', 'options': ['7', '10', '12', '14'], 'a': 2},
    {'q': '电脑中 1 字节（Byte）等于多少位（bit）？', 'options': ['4', '8', '16', '32'], 'a': 1},
    {'q': 'Minecraft 里红石粉的主要用途是？', 'options': ['合成药水', '传递信号', '染色羊毛', '制作火把'], 'a': 1},
    {'q': 'Minecraft 中水桶可以扑灭哪种方块的火？', 'options': ['基岩', '普通火焰', '灵魂火以外的岩浆', '闪电'], 'a': 1},
    {'q': '一年中有多少个月份有 31 天？', 'options': ['6', '7', '8', '5'], 'a': 1},
    {'q': '地球到月球的大致平均距离是？', 'options': ['3.8 万公里', '38 万公里', '380 万公里', '3800 公里'], 'a': 1},
    {'q': '以下哪种是编程语言？', 'options': ['HTML', 'Rust', 'JSON', 'PNG'], 'a': 1},
    {'q': '标准中国象棋棋盘上有多少个交叉点？', 'options': ['64', '81', '90', '100'], 'a': 2},
    {'q': '光的三原色是？', 'options': ['红黄蓝', '红绿蓝', '青品黄', '黑白灰'], 'a': 1},
    {'q': '《西游记》中孙悟空的法号是？', 'options': ['悟能', '悟净', '悟空', '玄奘'], 'a': 2},
    {'q': 'Minecraft 中附魔台周围最多摆多少个书架能满级附魔？', 'options': ['10', '12', '15', '20'], 'a': 2},
    {'q': '一周中第一天是星期几（按中国习惯）？', 'options': ['星期日', '星期一', '星期六', '星期五'], 'a': 1},
    {'q': '人体最大的器官是？', 'options': ['心脏', '肝脏', '皮肤', '肺'], 'a': 2},
    {'q': 'SQL 中查询数据用哪个关键字？', 'options': ['SELECT', 'UPDATE', 'DELETE', 'INSERT'], 'a': 0},
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    group_id TEXT NOT NULL, user_id TEXT NOT NULL, name TEXT NOT NULL DEFAULT '',
    points INTEGER NOT NULL DEFAULT 0,
    streak INTEGER NOT NULL DEFAULT 0, best_streak INTEGER NOT NULL DEFAULT 0,
    last_sign TEXT NOT NULL DEFAULT '', total_sign INTEGER NOT NULL DEFAULT 0,
    makeup INTEGER NOT NULL DEFAULT 0, double INTEGER NOT NULL DEFAULT 0,
    double_on INTEGER NOT NULL DEFAULT 0,
    last_lottery TEXT NOT NULL DEFAULT '', last_fortune TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '', titles TEXT NOT NULL DEFAULT '',
    chat_day TEXT NOT NULL DEFAULT '', chat_pts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (group_id, user_id)
);
CREATE TABLE IF NOT EXISTS tasks (
    group_id TEXT NOT NULL, user_id TEXT NOT NULL, day TEXT NOT NULL, key TEXT NOT NULL,
    progress INTEGER NOT NULL DEFAULT 0, claimed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (group_id, user_id, day, key)
);
CREATE TABLE IF NOT EXISTS redpackets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id TEXT NOT NULL, creator_id TEXT NOT NULL, creator_name TEXT NOT NULL DEFAULT '',
    total INTEGER NOT NULL, left INTEGER NOT NULL,
    count INTEGER NOT NULL, left_count INTEGER NOT NULL,
    created_at REAL NOT NULL, expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS redpacket_claims (
    rid INTEGER NOT NULL, user_id TEXT NOT NULL, amount INTEGER NOT NULL, at REAL NOT NULL,
    PRIMARY KEY (rid, user_id)
);
CREATE TABLE IF NOT EXISTS quizzes (
    group_id TEXT PRIMARY KEY, qid INTEGER NOT NULL,
    started_at REAL NOT NULL, expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS point_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, group_id TEXT, user_id TEXT,
    delta INTEGER, reason TEXT, at TEXT
);
"""

_USER_COLUMNS = {
    'name', 'points', 'streak', 'best_streak', 'last_sign', 'total_sign',
    'makeup', 'double', 'double_on', 'last_lottery', 'last_fortune',
    'title', 'titles', 'chat_day', 'chat_pts',
}


class PlayStore:
    """``play.db`` 的 SQLite 存储层（线程安全，简单锁 + 短事务）。"""

    def __init__(self, path: str = PLAY_DB_FILE) -> None:
        self.path = path
        d = os.path.dirname(os.path.abspath(path))
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute('PRAGMA journal_mode=WAL')
            self._conn.executescript(_SCHEMA_SQL)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.commit()
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------
    def ensure_user(self, group_id: str, user_id: str, name: str = '') -> Dict[str, Any]:
        gid, uid = str(group_id), str(user_id)
        with self._lock:
            row = self._conn.execute(
                'SELECT * FROM users WHERE group_id=? AND user_id=?', (gid, uid)).fetchone()
            now = _now_str()
            if row is None:
                self._conn.execute(
                    'INSERT INTO users(group_id,user_id,name,created_at,updated_at) '
                    'VALUES(?,?,?,?,?)', (gid, uid, str(name or ''), now, now))
                self._conn.commit()
            elif name and str(name) != (row['name'] or ''):
                self._conn.execute(
                    'UPDATE users SET name=?, updated_at=? WHERE group_id=? AND user_id=?',
                    (str(name), now, gid, uid))
                self._conn.commit()
            row = self._conn.execute(
                'SELECT * FROM users WHERE group_id=? AND user_id=?', (gid, uid)).fetchone()
            return dict(row) if row is not None else {}

    def get_user(self, group_id: str, user_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                'SELECT * FROM users WHERE group_id=? AND user_id=?',
                (str(group_id), str(user_id))).fetchone()
            return dict(row) if row is not None else None

    def update_user(self, group_id: str, user_id: str, **fields: Any) -> None:
        cols = [k for k in fields if k in _USER_COLUMNS]
        if not cols:
            return
        sets = ', '.join('%s=?' % k for k in cols) + ', updated_at=?'
        vals = [fields[k] for k in cols] + [_now_str()]
        with self._lock:
            self._conn.execute(
                'UPDATE users SET ' + sets + ' WHERE group_id=? AND user_id=?',
                vals + [str(group_id), str(user_id)])
            self._conn.commit()

    def add_points(self, group_id: str, user_id: str, delta: int,
                   reason: str = '') -> int:
        """加/扣积分（结果不会低于 0），返回新余额并写入流水。"""
        delta = int(delta)
        with self._lock:
            self._conn.execute(
                "UPDATE users SET points = MAX(0, points + ?), updated_at=? "
                "WHERE group_id=? AND user_id=?",
                (delta, _now_str(), str(group_id), str(user_id)))
            self._conn.execute(
                'INSERT INTO point_logs(group_id,user_id,delta,reason,at) VALUES(?,?,?,?,?)',
                (str(group_id), str(user_id), delta, str(reason), _now_str()))
            self._conn.commit()
            row = self._conn.execute(
                'SELECT points FROM users WHERE group_id=? AND user_id=?',
                (str(group_id), str(user_id))).fetchone()
            return int(row['points']) if row is not None else 0

    def spend_points(self, group_id: str, user_id: str, amount: int,
                     reason: str = '') -> bool:
        """余额足够才扣，原子操作。"""
        amount = int(amount)
        if amount <= 0:
            return True
        with self._lock:
            cur = self._conn.execute(
                'UPDATE users SET points = points - ?, updated_at=? '
                'WHERE group_id=? AND user_id=? AND points >= ?',
                (amount, _now_str(), str(group_id), str(user_id), amount))
            if cur.rowcount <= 0:
                self._conn.rollback()
                return False
            self._conn.execute(
                'INSERT INTO point_logs(group_id,user_id,delta,reason,at) VALUES(?,?,?,?,?)',
                (str(group_id), str(user_id), -amount, str(reason), _now_str()))
            self._conn.commit()
            return True

    def add_item(self, group_id: str, user_id: str, column: str, delta: int = 1) -> None:
        if column not in ('makeup', 'double'):
            return
        with self._lock:
            self._conn.execute(
                'UPDATE users SET %s = MAX(0, %s + ?), updated_at=? '
                'WHERE group_id=? AND user_id=?' % (column, column),
                (int(delta), _now_str(), str(group_id), str(user_id)))
            self._conn.commit()

    # ------------------------------------------------------------------
    def rank_of(self, group_id: str, user_id: str) -> int:
        with self._lock:
            u = self.get_user(group_id, user_id)
            if not u:
                return 0
            row = self._conn.execute(
                'SELECT COUNT(*) AS n FROM users WHERE group_id=? AND points > ?',
                (str(group_id), int(u.get('points') or 0))).fetchone()
            return int(row['n'] or 0) + 1

    def top_by_points(self, group_id: str, limit: int = 10) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                'SELECT * FROM users WHERE group_id=? AND (points > 0 OR total_sign > 0) '
                'ORDER BY points DESC, total_sign DESC, user_id ASC LIMIT ?',
                (str(group_id), int(limit))).fetchall()
            return [dict(r) for r in rows]

    def top_by_streak(self, group_id: str, limit: int = 10) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                'SELECT * FROM users WHERE group_id=? AND (best_streak > 0 OR streak > 0) '
                'ORDER BY best_streak DESC, streak DESC, points DESC LIMIT ?',
                (str(group_id), int(limit))).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    def task_bump(self, group_id: str, user_id: str, day: str, key: str,
                  delta: int = 1) -> int:
        with self._lock:
            self._conn.execute(
                'INSERT INTO tasks(group_id,user_id,day,key,progress) VALUES(?,?,?,?,?) '
                'ON CONFLICT(group_id,user_id,day,key) '
                'DO UPDATE SET progress = progress + excluded.progress',
                (str(group_id), str(user_id), day, key, int(delta)))
            self._conn.commit()
            row = self._conn.execute(
                'SELECT progress FROM tasks WHERE group_id=? AND user_id=? AND day=? AND key=?',
                (str(group_id), str(user_id), day, key)).fetchone()
            return int(row['progress']) if row is not None else 0

    def task_get(self, group_id: str, user_id: str, day: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                'SELECT * FROM tasks WHERE group_id=? AND user_id=? AND day=?',
                (str(group_id), str(user_id), day)).fetchall()
            return [dict(r) for r in rows]

    def task_claim(self, group_id: str, user_id: str, day: str, key: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                'UPDATE tasks SET claimed=1 WHERE group_id=? AND user_id=? AND day=? '
                'AND key=? AND claimed=0',
                (str(group_id), str(user_id), day, key))
            self._conn.commit()
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    def redpacket_create(self, group_id: str, creator_id: str, creator_name: str,
                         total: int, count: int, expire_seconds: int) -> int:
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                'INSERT INTO redpackets(group_id,creator_id,creator_name,total,left,count,'
                'left_count,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?,?)',
                (str(group_id), str(creator_id), str(creator_name), int(total), int(total),
                 int(count), int(count), now, now + float(expire_seconds)))
            self._conn.commit()
            return int(cur.lastrowid)

    def redpacket_grab(self, group_id: str, user_id: str) -> Dict[str, Any]:
        """抢一个当前群里最新的、还有剩余且本人没抢过的红包。

        返回 ``{'ok': bool, 'reason': str, 'amount': int, 'left': int,
        'left_count': int, 'rid': int, 'creator_name': str}``。
        """
        now = time.time()
        uid = str(user_id)
        with self._lock:
            rows = self._conn.execute(
                'SELECT * FROM redpackets WHERE group_id=? AND left_count > 0 AND left > 0 '
                'AND expires_at > ? ORDER BY id DESC LIMIT 20',
                (str(group_id), now)).fetchall()
            target = None
            for r in rows:
                if str(r['creator_id']) == uid:
                    continue
                claimed = self._conn.execute(
                    'SELECT 1 FROM redpacket_claims WHERE rid=? AND user_id=?',
                    (int(r['id']), uid)).fetchone()
                if claimed is None:
                    target = r
                    break
            if target is None:
                return {'ok': False, 'reason': 'none'}
            left = int(target['left'])
            left_count = int(target['left_count'])
            if left_count <= 1:
                amount = left
            else:
                cap = left - (left_count - 1)
                avg = max(1, int(left / left_count * 2))
                amount = random.randint(1, max(1, min(cap, avg)))
            amount = max(1, min(amount, left))
            self._conn.execute(
                'UPDATE redpackets SET left = left - ?, left_count = left_count - 1 '
                'WHERE id=?', (amount, int(target['id'])))
            self._conn.execute(
                'INSERT INTO redpacket_claims(rid,user_id,amount,at) VALUES(?,?,?,?)',
                (int(target['id']), uid, amount, now))
            self._conn.commit()
            return {'ok': True, 'reason': '', 'amount': amount,
                    'left': left - amount, 'left_count': left_count - 1,
                    'rid': int(target['id']),
                    'creator_name': str(target['creator_name'] or '')}

    # ------------------------------------------------------------------
    def quiz_get(self, group_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                'SELECT * FROM quizzes WHERE group_id=?', (str(group_id),)).fetchone()
            return dict(row) if row is not None else None

    def quiz_set(self, group_id: str, qid: int, start: float, expire: float) -> None:
        with self._lock:
            self._conn.execute(
                'INSERT INTO quizzes(group_id,qid,started_at,expires_at) VALUES(?,?,?,?) '
                'ON CONFLICT(group_id) DO UPDATE SET qid=excluded.qid, '
                'started_at=excluded.started_at, expires_at=excluded.expires_at',
                (str(group_id), int(qid), float(start), float(expire)))
            self._conn.commit()

    def quiz_clear(self, group_id: str) -> None:
        with self._lock:
            self._conn.execute('DELETE FROM quizzes WHERE group_id=?', (str(group_id),))
            self._conn.commit()


# ----------------------------------------------------------------------
# 玩法调度
# ----------------------------------------------------------------------
class Play:
    """群内玩法调度器：解析触发词、执行规则、组织回复文本。"""

    def __init__(self, config: PlayConfig,
                 send_group: Callable[[str, str, str], bool],
                 on_log: Callable[[str, str], None],
                 affinity: Optional[object] = None,
                 store: Optional[PlayStore] = None) -> None:
        self.config = config
        self._send_group = send_group      # (groupId, text, atSender) -> bool
        self._log = on_log                 # (level, message)
        self.affinity = affinity
        self.store = store or PlayStore()
        self._lock = threading.Lock()
        self._last_cmd_at: Dict[Tuple[str, str, str], float] = {}
        # 由 Interactions 注入：某群是否允许触发好感度签到（尊重单群覆盖）
        self.checkin_gate: Optional[Callable[[str], bool]] = None

    # ------------------------------------------------------------------
    def load(self, config: PlayConfig) -> None:
        self.config = config

    @property
    def enabled(self) -> bool:
        return bool(self.config.enabled)

    def _send(self, group_id: str, text: str, sender_id: str) -> None:
        try:
            self._send_group(group_id, text, sender_id)
        except Exception as e:  # noqa: BLE001
            self._log('error', '玩法回复发送失败: ' + str(e))

    def _bump_play_task(self, group_id: str, user_id: str) -> None:
        try:
            self.store.task_bump(group_id, user_id, _day(), 'play', 1)
        except Exception:  # noqa: BLE001
            pass

    def _cool_ok(self, group_id: str, user_id: str, cmd: str, seconds: float) -> bool:
        now = time.time()
        key = (str(group_id), str(user_id), cmd)
        with self._lock:
            last = self._last_cmd_at.get(key, 0.0)
            if seconds > 0 and now - last < seconds:
                return False
            self._last_cmd_at[key] = now
            return True

    # ------------------------------------------------------------------
    def observe(self, group_id: str, user_id: str, name: str = '') -> None:
        """每条群消息调用：记录聊天积分与任务进度（失败不影响主流程）。"""
        if not self.enabled or not group_id or not user_id:
            return
        cfg = self.config
        try:
            self.store.ensure_user(group_id, user_id, name)
            today = _day()
            cap = int(cfg.chatPointsDailyCap or 0)
            per = int(cfg.chatPoints or 0)
            if cap > 0 and per > 0:
                u = self.store.get_user(group_id, user_id) or {}
                earned = int(u.get('chat_pts') or 0) if u.get('chat_day') == today else 0
                room = cap - earned
                if room > 0:
                    add = min(per, room)
                    self.store.add_points(group_id, user_id, add, 'chat')
                    self.store.update_user(group_id, user_id, chat_day=today,
                                           chat_pts=earned + add)
            self.store.task_bump(group_id, user_id, today, 'chat', 1)
        except Exception as e:  # noqa: BLE001
            self._log('warn', '玩法记录出错: ' + str(e))

    # ------------------------------------------------------------------
    def handle(self, content: str, group_id: str, sender_id: str,
               sender: str) -> bool:
        """尝试消费一条群消息；返回 True 表示已作为玩法命令处理。"""
        if not self.enabled:
            return False
        content = (content or '').strip()
        group_id = str(group_id or '')
        sender_id = str(sender_id or '')
        if not content or not group_id or not sender_id:
            return False
        sender = sender or '群友'
        cfg = self.config

        # 触发词 → 处理函数（长的放前面，避免前缀互相吞）
        dispatch = (
            (cfg.redpacketTrigger, self._cmd_redpacket),
            (cfg.grabTrigger, self._cmd_grab),
            (cfg.makeupTrigger, self._cmd_makeup),
            (cfg.doubleTrigger, self._cmd_double),
            (cfg.fortuneTrigger, self._cmd_fortune),
            (cfg.lotteryTrigger, self._cmd_lottery),
            (cfg.profileTrigger, self._cmd_profile),
            (cfg.pointsTrigger, self._cmd_points),
            (cfg.shopTrigger, self._cmd_shop),
            (cfg.buyTrigger, self._cmd_buy),
            (cfg.rankTrigger, self._cmd_rank),
            (cfg.taskTrigger, self._cmd_task),
            (cfg.claimTrigger, self._cmd_claim),
            (cfg.rpsTrigger, self._cmd_rps),
            (cfg.diceTrigger, self._cmd_dice),
            (cfg.quizTrigger, self._cmd_quiz),
            (cfg.answerTrigger, self._cmd_answer),
            (cfg.titleTrigger, self._cmd_title),
            (cfg.signTrigger, self._cmd_sign),
            (cfg.helpTrigger, self._cmd_help),
            (cfg.helpAlias, self._cmd_help),
        )
        for trigger, fn in dispatch:
            rest = _after_trigger(content, trigger)
            if rest is None:
                continue
            try:
                self.store.ensure_user(group_id, sender_id, sender)
                fn(group_id, sender_id, sender, rest)
            except Exception as e:  # noqa: BLE001
                self._log('error', '玩法命令出错: ' + str(e))
            return True
        return False

    # ------------------------------------------------------------------
    # 1. 签到（+ 好感度签到 + 连签/翻倍卡）
    # ------------------------------------------------------------------
    def _cmd_sign(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        cfg = self.config
        u = self.store.get_user(group_id, user_id) or {}
        today = _day()
        yesterday = _day(-1)
        if u.get('last_sign') == today:
            self._send(group_id,
                       f'{sender} 今天已经签过到啦，明天再来～（已连签 {int(u.get("streak") or 0)} 天）',
                       user_id)
            return
        streak = int(u.get('streak') or 0) + 1 if u.get('last_sign') == yesterday else 1
        best = max(int(u.get('best_streak') or 0), streak)
        base = int(cfg.signBase) + min(int(cfg.signStreakBonusCap),
                                       max(0, streak - 1) * int(cfg.signStreakBonus))
        doubled = bool(int(u.get('double_on') or 0))
        gained = base * (int(cfg.doubleMultiplier) if doubled else 1)
        new_points = self.store.add_points(group_id, user_id, gained, 'sign')
        self.store.update_user(
            group_id, user_id, streak=streak, best_streak=best, last_sign=today,
            total_sign=int(u.get('total_sign') or 0) + 1,
            double_on=0 if doubled else int(u.get('double_on') or 0))
        self.store.task_bump(group_id, user_id, today, 'sign', 1)
        self._bump_play_task(group_id, user_id)

        # 好感度侧的每日签到（如果配置开启）
        aff_txt = ''
        gate = self.checkin_gate
        if self.affinity is not None and (gate is None or gate(group_id)):
            try:
                aff_cfg = getattr(self.affinity, 'config', None)
                if aff_cfg is not None and getattr(aff_cfg, 'checkinEnabled', False):
                    res = self.affinity.checkin(group_id, user_id, sender)
                    if res:
                        aff_txt = f' · 好感度 +{res["gained"]}（{res["score"]} {res["title"]}）'
            except Exception as e:  # noqa: BLE001
                self._log('warn', '签到好感度出错: ' + str(e))

        parts = [f'✅ {sender} 签到成功！积分 +{gained}']
        if doubled:
            parts.append(f'（翻倍卡生效 ×{int(cfg.doubleMultiplier)}）')
        bonus_note = ''
        if streak > 1 and int(cfg.signStreakBonus) > 0:
            bonus_note = '（含连签加成）'
        parts.append(f'{bonus_note} · 连签 {streak} 天 · 现在 {new_points} 积分{aff_txt}')
        self._send(group_id, ''.join(parts), user_id)
        self._log('info', f'玩法·签到: {sender} +{gained} -> {new_points}（连签 {streak}）')

    # ------------------------------------------------------------------
    # 2. 积分 / 3. 个人资料
    # ------------------------------------------------------------------
    def _cmd_points(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        u = self.store.get_user(group_id, user_id) or {}
        pts = int(u.get('points') or 0)
        lv, lv_title = level_of(pts)
        rank = self.store.rank_of(group_id, user_id)
        signed = '已签' if u.get('last_sign') == _day() else '未签'
        nxt = LEVELS[lv] if lv < len(LEVELS) else None
        nxt_txt = f'（距 Lv.{lv + 1} 还差 {nxt - pts}）' if nxt is not None else '（已满级）'
        text = (f'【积分】{sender}\n'
                f'积分：{pts} 分 · Lv.{lv} {lv_title}{nxt_txt}\n'
                f'本群排名：第 {rank} 名 · 连签 {int(u.get("streak") or 0)} 天（最长 {int(u.get("best_streak") or 0)} 天，今日{signed}）\n'
                f'卡券：补签卡 {int(u.get("makeup") or 0)} 张 · 翻倍卡 {int(u.get("double") or 0)} 张')
        self._send(group_id, text, user_id)

    def _cmd_profile(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        u = self.store.get_user(group_id, user_id) or {}
        pts = int(u.get('points') or 0)
        lv, lv_title = level_of(pts)
        rank = self.store.rank_of(group_id, user_id)
        lines = [f'【个人资料】{sender}',
                 f'积分 {pts} · Lv.{lv} {lv_title} · 本群第 {rank} 名',
                 f'连签 {int(u.get("streak") or 0)} 天（最长 {int(u.get("best_streak") or 0)}）· '
                 f'累计签到 {int(u.get("total_sign") or 0)} 天',
                 f'补签卡 {int(u.get("makeup") or 0)} · 翻倍卡 {int(u.get("double") or 0)}'
                 + (' · 下次签到加倍中' if int(u.get('double_on') or 0) else '')]
        if self.affinity is not None:
            try:
                score = int(self.affinity.score(group_id, user_id))
                lines.append(f'好感度 {score}（{self.affinity.title(score)}）')
            except Exception:  # noqa: BLE001
                pass
        title = str(u.get('title') or '')
        owned = [t for t in str(u.get('titles') or '').split(',') if t]
        lines.append(f'当前称号：{title or "（无）"} · 已拥有：{"、".join(owned) or "无"}')
        self._send(group_id, '\n'.join(lines), user_id)

    # ------------------------------------------------------------------
    # 4. 每日任务
    # ------------------------------------------------------------------
    def _task_target(self, key: str) -> int:
        cfg = self.config
        if key == 'chat':
            return max(1, int(cfg.taskChatTarget))
        return 1

    def _task_reward(self, key: str) -> int:
        cfg = self.config
        return {'sign': int(cfg.taskSignReward), 'chat': int(cfg.taskChatReward),
                'play': int(cfg.taskPlayReward)}.get(key, 0)

    def _task_label(self, key: str) -> str:
        cfg = self.config
        return {'sign': '每日签到', 'chat': f'群聊 {int(cfg.taskChatTarget)} 条',
                'play': '使用任意玩法命令'}.get(key, key)

    def _cmd_task(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        today = _day()
        rows = {r['key']: r for r in self.store.task_get(group_id, user_id, today)}
        lines = [f'【每日任务 · {today}】']
        for key in ('sign', 'chat', 'play'):
            r = rows.get(key) or {}
            prog = min(self._task_target(key), int(r.get('progress') or 0))
            target = self._task_target(key)
            reward = self._task_reward(key)
            if r.get('claimed'):
                mark, tail = '✅', '已领取'
            elif prog >= target:
                mark, tail = '🎁', '已完成，发 /领取 领取'
            else:
                mark, tail = '⬜', f'{prog}/{target}'
            lines.append(f'{mark} {self._task_label(key)}（+{reward} 积分） {tail}')
        lines.append('发 /领取 一键领取已完成的任务奖励')
        self._send(group_id, '\n'.join(lines), user_id)

    def _cmd_claim(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        today = _day()
        rows = {r['key']: r for r in self.store.task_get(group_id, user_id, today)}
        want = None
        low = (rest or '').strip().lower()
        if low:
            for key in ('sign', 'chat', 'play'):
                if low in key or low in self._task_label(key) or low in (
                        {'sign': '签到', 'chat': '群聊', 'play': '玩法'}[key]):
                    want = key
                    break
            if want is None:
                self._send(group_id, '没找到这个任务，发 /任务 看看今日任务列表～', user_id)
                return
        keys = [want] if want else ['sign', 'chat', 'play']
        got = 0
        claimed_labels = []
        for key in keys:
            r = rows.get(key) or {}
            if r.get('claimed'):
                continue
            if int(r.get('progress') or 0) < self._task_target(key):
                continue
            if not self.store.task_claim(group_id, user_id, today, key):
                continue
            reward = self._task_reward(key)
            got += reward
            claimed_labels.append(self._task_label(key))
        if not claimed_labels:
            msg = '这个任务还没完成呢～' if want else '现在没有可领取的任务奖励，发 /任务 看看进度吧。'
            self._send(group_id, msg, user_id)
            return
        new_points = self.store.add_points(group_id, user_id, got, 'task')
        self._send(group_id,
                   f'🎁 已领取：{"、".join(claimed_labels)} · 积分 +{got} · 现在 {new_points} 积分',
                   user_id)

    # ------------------------------------------------------------------
    # 5. 商店 / 购买
    # ------------------------------------------------------------------
    def _cmd_shop(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        cfg = self.config
        u = self.store.get_user(group_id, user_id) or {}
        titles = cfg.title_list()
        lines = [f'【积分商店】你现在有 {int(u.get("points") or 0)} 积分',
                 f'· 补签卡 {int(cfg.makeupPrice)} 积分：/购买 补签卡（补回昨天漏签）',
                 f'· 翻倍卡 {int(cfg.doublePrice)} 积分：/购买 翻倍卡（下次签到 ×{int(cfg.doubleMultiplier)}）',
                 f'· 称号 {int(cfg.titlePrice)} 积分：/购买 称号 名称（可用：{"、".join(titles) or "暂无"}）',
                 f'库存：补签卡 {int(u.get("makeup") or 0)} · 翻倍卡 {int(u.get("double") or 0)}']
        self._send(group_id, '\n'.join(lines), user_id)

    def _cmd_buy(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        cfg = self.config
        arg = (rest or '').strip()
        if not arg:
            self._send(group_id, f'用法：/购买 补签卡 · /购买 翻倍卡 · /购买 称号 名称\n发 /商店 看价格。', user_id)
            return
        u = self.store.get_user(group_id, user_id) or {}
        points = int(u.get('points') or 0)
        if arg in ('补签卡', '补签'):
            price = int(cfg.makeupPrice)
            if points < price:
                self._send(group_id, f'积分不够，补签卡需要 {price} 积分（你现在 {points}）。', user_id)
                return
            if not self.store.spend_points(group_id, user_id, price, 'buy_makeup'):
                self._send(group_id, '扣积分失败，再试一次吧。', user_id)
                return
            self.store.add_item(group_id, user_id, 'makeup', 1)
            self._send(group_id, f'🛒 购买成功：补签卡 ×1（-{price} 积分，剩 {points - price}）', user_id)
            return
        if arg in ('翻倍卡', '翻倍'):
            price = int(cfg.doublePrice)
            if points < price:
                self._send(group_id, f'积分不够，翻倍卡需要 {price} 积分（你现在 {points}）。', user_id)
                return
            if not self.store.spend_points(group_id, user_id, price, 'buy_double'):
                self._send(group_id, '扣积分失败，再试一次吧。', user_id)
                return
            self.store.add_item(group_id, user_id, 'double', 1)
            self._send(group_id, f'🛒 购买成功：翻倍卡 ×1（-{price} 积分，剩 {points - price}）', user_id)
            return
        m = re.match(r'^称号\s*(.+)$', arg)
        if m or arg.startswith('称号'):
            name = (m.group(1).strip() if m else '')
            titles = cfg.title_list()
            if not name:
                self._send(group_id, f'用法：/购买 称号 名称]，可选：{"、".join(titles) or "暂无"}', user_id)
                return
            if name not in titles:
                self._send(group_id, f'没有「{name}」这个称号，可选：{"、".join(titles) or "暂无"}', user_id)
                return
            owned = [t for t in str(u.get('titles') or '').split(',') if t]
            if name in owned:
                self._send(group_id, f'你已经拥有称号「{name}」啦，发 /称号 {name} 装备。', user_id)
                return
            price = int(cfg.titlePrice)
            if points < price:
                self._send(group_id, f'积分不够，称号需要 {price} 积分（你现在 {points}）。', user_id)
                return
            if not self.store.spend_points(group_id, user_id, price, 'buy_title'):
                self._send(group_id, '扣积分失败，再试一次吧。', user_id)
                return
            owned.append(name)
            self.store.update_user(group_id, user_id, titles=','.join(owned))
            self._send(group_id,
                       f'🛒 购买成功：称号「{name}」（-{price} 积分，剩 {points - price}）\n发 /称号 {name} 装备它。',
                       user_id)
            return
        self._send(group_id, f'没这个商品～ 发 /商店 看看能买什么。', user_id)

    # ------------------------------------------------------------------
    # 6. 补签 / 7. 翻倍卡
    # ------------------------------------------------------------------
    def _cmd_makeup(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        cfg = self.config
        u = self.store.get_user(group_id, user_id) or {}
        today, yesterday, before = _day(), _day(-1), _day(-2)
        if u.get('last_sign') == today:
            self._send(group_id, f'{sender} 今天已经签过到啦，不用补签～', user_id)
            return
        if u.get('last_sign') == yesterday:
            self._send(group_id, f'{sender} 昨天已经签过到啦，直接发 /签到 就行～', user_id)
            return
        if int(u.get('makeup') or 0) <= 0:
            self._send(group_id,
                       f'{sender} 没有补签卡，去 /商店 买一张（{int(cfg.makeupPrice)} 积分/张）。',
                       user_id)
            return
        if u.get('last_sign') == before:
            streak = int(u.get('streak') or 0) + 1
        else:
            streak = 1
        self.store.add_item(group_id, user_id, 'makeup', -1)
        self.store.update_user(group_id, user_id, last_sign=yesterday, streak=streak,
                               best_streak=max(int(u.get('best_streak') or 0), streak),
                               total_sign=int(u.get('total_sign') or 0) + 1)
        self._send(group_id,
                   f'🩹 {sender} 补签成功！已补回 {yesterday}，连签延续为 {streak} 天'
                   f'（剩余补签卡 {int(u.get("makeup") or 0) - 1} 张）\n发 /签到 可以继续签今天～',
                   user_id)
        self._log('info', f'玩法·补签: {sender} → 连签 {streak}')

    def _cmd_double(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        cfg = self.config
        u = self.store.get_user(group_id, user_id) or {}
        if int(u.get('double_on') or 0):
            self._send(group_id, f'{sender} 已经有翻倍效果啦，下次签到自动生效～', user_id)
            return
        if int(u.get('double') or 0) <= 0:
            self._send(group_id,
                       f'{sender} 没有翻倍卡，去 /商店 买一张（{int(cfg.doublePrice)} 积分/张）。',
                       user_id)
            return
        self.store.add_item(group_id, user_id, 'double', -1)
        self.store.update_user(group_id, user_id, double_on=1)
        self._send(group_id,
                   f'✨ {sender} 使用了翻倍卡：下次签到积分 ×{int(cfg.doubleMultiplier)}'
                   f'（剩余翻倍卡 {int(u.get("double") or 0) - 1} 张）',
                   user_id)

    # ------------------------------------------------------------------
    # 8. 今日运势
    # ------------------------------------------------------------------
    def _fortune(self, group_id: str, user_id: str) -> Dict[str, Any]:
        day = _day()
        seed = int(hashlib.md5(f'{day}|{group_id}|{user_id}'.encode('utf-8')).hexdigest(), 16)
        def pick(n, salt):
            return (seed >> (salt * 7)) % n
        level_name, stars = FORTUNE_LEVELS[pick(len(FORTUNE_LEVELS), 0)]
        sub = {}
        for i, name in enumerate(('财运', '桃花', '事业', '运气')):
            sub[name] = 1 + pick(5, i + 1)
        cfg = self.config
        span = max(0, int(cfg.fortuneBonusMax) - int(cfg.fortuneBonusMin))
        bonus = int(cfg.fortuneBonusMin) + (pick(span + 1, 9) if span else 0)
        return {'day': day, 'level': level_name, 'stars': stars, 'sub': sub,
                'bonus': bonus, 'color': FORTUNE_COLORS[pick(len(FORTUNE_COLORS), 6)],
                'num': pick(10, 7), 'item': FORTUNE_ITEMS[pick(len(FORTUNE_ITEMS), 8)],
                'do': (FORTUNE_DO[pick(len(FORTUNE_DO), 10)],
                       FORTUNE_DO[pick(len(FORTUNE_DO), 11)]),
                'dont': (FORTUNE_DONT[pick(len(FORTUNE_DONT), 12)],
                         FORTUNE_DONT[pick(len(FORTUNE_DONT), 13)])}

    def _cmd_fortune(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        f = self._fortune(group_id, user_id)
        u = self.store.get_user(group_id, user_id) or {}
        first_today = u.get('last_fortune') != f['day']
        bonus_txt = ''
        if first_today and f['bonus'] > 0:
            new_pts = self.store.add_points(group_id, user_id, f['bonus'], 'fortune')
            self.store.update_user(group_id, user_id, last_fortune=f['day'])
            self._bump_play_task(group_id, user_id)
            bonus_txt = f'\n运势积分 +{f["bonus"]}（现在 {new_pts} 积分）'
        sub = f['sub']
        lines = [
            f'【今日运势 · {f["day"]}】{sender}',
            f'{f["level"]} {f["stars"]}',
            f'财运 {"★" * sub["财运"]} · 桃花 {"★" * sub["桃花"]} · '
            f'事业 {"★" * sub["事业"]} · 运气 {"★" * sub["运气"]}',
            f'幸运色：{f["color"]} · 幸运数字：{f["num"]} · 幸运物：{f["item"]}',
            f'宜：{"、".join(f["do"])}',
            f'忌：{"、".join(f["dont"])}',
        ]
        self._send(group_id, '\n'.join(lines) + bonus_txt, user_id)

    # ------------------------------------------------------------------
    # 9. 排行榜
    # ------------------------------------------------------------------
    def _cmd_rank(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        arg = (rest or '').strip().lower()
        medals = ('🥇', '🥈', '🥉')
        if arg in ('好感', '好感度', 'affinity'):
            if self.affinity is None:
                self._send(group_id, '好感度排行榜暂时不可用。', user_id)
                return
            try:
                rows = self.affinity.top(group_id, 10)
            except Exception as e:  # noqa: BLE001
                self._send(group_id, '读取好感度排行榜失败：' + str(e), user_id)
                return
            if not rows:
                self._send(group_id, '本群还没有好感度记录，先和大家聊聊天吧～', user_id)
                return
            lines = ['【好感度排行榜 · 本群】']
            for i, r in enumerate(rows):
                mark = medals[i] if i < 3 else f'{i + 1}.'
                lines.append(f'{mark} {r[2] or r[0]} · {r[1]}')
            self._send(group_id, '\n'.join(lines), user_id)
            return
        if arg in ('连签', '签到', 'streak'):
            rows = self.store.top_by_streak(group_id, 10)
            if not rows:
                self._send(group_id, '本群还没有签到记录，发 /签到 抢个第一吧～', user_id)
                return
            lines = ['【连签排行榜 · 本群】']
            for i, r in enumerate(rows):
                mark = medals[i] if i < 3 else f'{i + 1}.'
                lines.append(f'{mark} {r.get("name") or r["user_id"]} · 最长连签 {int(r["best_streak"])} 天'
                             f'（当前 {int(r["streak"])} 天）')
            self._send(group_id, '\n'.join(lines), user_id)
            return
        rows = self.store.top_by_points(group_id, 10)
        if not rows:
            self._send(group_id, '本群还没有积分记录，发 /签到 抢个第一吧～', user_id)
            return
        lines = ['【积分排行榜 · 本群】']
        for i, r in enumerate(rows):
            mark = medals[i] if i < 3 else f'{i + 1}.'
            title = f'「{r["title"]}」' if r.get('title') else ''
            lines.append(f'{mark} {r.get("name") or r["user_id"]}{title} · {int(r["points"])} 分 · 连签 {int(r["streak"])} 天')
        my_rank = self.store.rank_of(group_id, user_id)
        u = self.store.get_user(group_id, user_id) or {}
        lines.append(f'你排第 {my_rank} 名（{int(u.get("points") or 0)} 分）')
        self._send(group_id, '\n'.join(lines), user_id)

    # ------------------------------------------------------------------
    # 10. 猜拳
    # ------------------------------------------------------------------
    _RPS_BEATS = {'石头': '剪刀', '剪刀': '布', '布': '石头'}
    _RPS_ALIAS = {'石头': '石头', '拳头': '石头', 'rock': '石头', 'r': '石头',
                  '剪刀': '剪刀', '剪子': '剪刀', 'scissors': '剪刀', 's': '剪刀',
                  '布': '布', 'paper': '布', 'p': '布'}

    def _cmd_rps(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        cfg = self.config
        arg = (rest or '').strip().lower()
        mine = self._RPS_ALIAS.get(arg)
        if not mine:
            self._send(group_id, f'用法：/猜拳 石头|剪刀|布（押注 {int(cfg.rpsStake)} 积分）', user_id)
            return
        if not self._cool_ok(group_id, user_id, 'rps', 3):
            self._send(group_id, '出拳太快啦，喘口气再来～', user_id)
            return
        stake = int(cfg.rpsStake)
        u = self.store.get_user(group_id, user_id) or {}
        points = int(u.get('points') or 0)
        if stake > 0 and points < stake:
            self._send(group_id, f'积分不足，猜拳押注需要 {stake} 积分（你现在 {points}）。', user_id)
            return
        bot = random.choice(('石头', '剪刀', '布'))
        self._bump_play_task(group_id, user_id)
        if bot == mine:
            self._send(group_id, f'✊ 你出 {mine}，我出 {bot}——平局！不输不赢（现在 {points} 积分）', user_id)
            return
        if self._RPS_BEATS[mine] == bot:
            new_pts = self.store.add_points(group_id, user_id, stake, 'rps_win')
            self._send(group_id, f'🎉 你出 {mine}，我出 {bot}——你赢了！积分 +{stake}（现在 {new_pts} 积分）', user_id)
        else:
            new_pts = self.store.add_points(group_id, user_id, -stake, 'rps_lose')
            self._send(group_id, f'😵 你出 {mine}，我出 {bot}——你输了…积分 -{stake}（现在 {new_pts} 积分）', user_id)

    # ------------------------------------------------------------------
    # 11. 骰子
    # ------------------------------------------------------------------
    def _cmd_dice(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        cfg = self.config
        if not self._cool_ok(group_id, user_id, 'dice', 3):
            self._send(group_id, '骰子还没停稳呢，等两秒再掷～', user_id)
            return
        n = random.randint(1, 6)
        self._bump_play_task(group_id, user_id)
        if n == 6:
            new_pts = self.store.add_points(group_id, user_id, int(cfg.diceReward), 'dice')
            self._send(group_id, f'🎲 你掷出了 6 点！幸运奖励 +{int(cfg.diceReward)} 积分（现在 {new_pts} 积分）', user_id)
        elif n == 1:
            self._send(group_id, f'🎲 你掷出了 1 点…手气有点背，下次一定！', user_id)
        else:
            self._send(group_id, f'🎲 你掷出了 {n} 点，就差一点点（6 点有 +{int(cfg.diceReward)} 积分）', user_id)

    # ------------------------------------------------------------------
    # 12. 红包
    # ------------------------------------------------------------------
    def _cmd_redpacket(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        cfg = self.config
        parts = [p for p in re.split(r'[\s,，/×x*]+', (rest or '').strip()) if p]
        if len(parts) < 2:
            self._send(group_id, f'用法：/红包 总积分 个数]，例如 /红包 100 5（最少 {int(cfg.redpacketMin)} 积分）', user_id)
            return
        try:
            total, count = int(parts[0]), int(parts[1])
        except ValueError:
            self._send(group_id, '红包参数要是数字，例如 /红包 100 5', user_id)
            return
        if total < int(cfg.redpacketMin):
            self._send(group_id, f'红包总积分最少 {int(cfg.redpacketMin)} 分。', user_id)
            return
        if count < 1 or count > int(cfg.redpacketMaxCount):
            self._send(group_id, f'红包个数要在 1～{int(cfg.redpacketMaxCount)} 之间。', user_id)
            return
        if count > total:
            self._send(group_id, '每个红包至少 1 积分，个数不能超过总积分哦。', user_id)
            return
        u = self.store.get_user(group_id, user_id) or {}
        points = int(u.get('points') or 0)
        if points < total:
            self._send(group_id, f'积分不够，发 {total} 积分的红包你只有 {points} 分。', user_id)
            return
        if not self.store.spend_points(group_id, user_id, total, 'redpacket'):
            self._send(group_id, '扣积分失败，再发一次试试。', user_id)
            return
        self.store.redpacket_create(group_id, user_id, sender, total, count,
                                    int(cfg.redpacketExpireSeconds))
        self._bump_play_task(group_id, user_id)
        self._send(group_id,
                   f'🧧 {sender} 发了一个红包（{total} 积分 / {count} 个），'
                   f'群友发 /抢红包 来抢！（{int(cfg.redpacketExpireSeconds) // 60} 分钟内有效）',
                   user_id)
        self._log('info', f'玩法·红包: {sender} 发了 {total} 积分 / {count} 个')

    def _cmd_grab(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        res = self.store.redpacket_grab(group_id, user_id)
        if not res.get('ok'):
            self._send(group_id, f'{sender} 手慢了，群里现在没有能抢的红包～', user_id)
            return
        if res['left_count'] <= 0 or res['left'] <= 0:
            new_pts = self.store.add_points(group_id, user_id, res['amount'], 'redpacket_grab')
            self._send(group_id,
                       f'🧧 {sender} 抢到了 {res["amount"]} 积分！红包被抢光啦（现在 {new_pts} 积分）',
                       user_id)
        else:
            new_pts = self.store.add_points(group_id, user_id, res['amount'], 'redpacket_grab')
            self._send(group_id,
                       f'🧧 {sender} 抢到了 {res["amount"]} 积分！'
                       f'红包还剩 {res["left_count"]} 个 / {res["left"]} 积分（现在 {new_pts} 积分）',
                       user_id)

    # ------------------------------------------------------------------
    # 13. 答题
    # ------------------------------------------------------------------
    def _quiz_text(self, q: Dict[str, Any], seconds: int) -> str:
        letters = 'ABCD'
        opts = '  '.join(f'{letters[i]}. {o}' for i, o in enumerate(q['options']))
        return (f'【答题】{q["q"]}\n{opts}\n'
                f'{seconds} 秒内发 /答案 选项字母或内容，答对 +{int(self.config.quizReward)} 积分')

    def _cmd_quiz(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        cfg = self.config
        now = time.time()
        active = self.store.quiz_get(group_id)
        if active is not None:
            if float(active['expires_at']) > now:
                q = QUIZ_BANK[int(active['qid']) % len(QUIZ_BANK)]
                self._send(group_id, '本群还有一道题没答完：\n' +
                           self._quiz_text(q, max(1, int(float(active['expires_at']) - now))),
                           user_id)
                return
            self.store.quiz_clear(group_id)
        qid = random.randrange(len(QUIZ_BANK))
        self.store.quiz_set(group_id, qid, now, now + float(cfg.quizTimeoutSeconds))
        self._bump_play_task(group_id, user_id)
        self._send(group_id, self._quiz_text(QUIZ_BANK[qid], int(cfg.quizTimeoutSeconds)), user_id)

    def _cmd_answer(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        cfg = self.config
        ans = (rest or '').strip()
        if not ans:
            self._send(group_id, '用法：/答案 A（或直接写选项内容）', user_id)
            return
        active = self.store.quiz_get(group_id)
        if active is None:
            self._send(group_id, '现在没有正在进行的答题，发 /答题 开始一道吧～', user_id)
            return
        if float(active['expires_at']) <= time.time():
            q = QUIZ_BANK[int(active['qid']) % len(QUIZ_BANK)]
            self.store.quiz_clear(group_id)
            self._send(group_id,
                       f'这道题已经超时啦，答案是 {chr(65 + int(q["a"]))}. {q["options"][int(q["a"])]}',
                       user_id)
            return
        q = QUIZ_BANK[int(active['qid']) % len(QUIZ_BANK)]
        correct_idx = int(q['a'])
        norm = ans.upper().strip().rstrip('.。')
        letters = 'ABCD'
        picked = None
        if len(norm) == 1 and norm in letters[:len(q['options'])]:
            picked = letters.index(norm)
        else:
            for i, o in enumerate(q['options']):
                if norm == str(o).upper().strip():
                    picked = i
                    break
        if picked is None:
            self._send(group_id, '答案格式不对，发选项字母（A/B/C/D）或选项内容～', user_id)
            return
        if picked == correct_idx:
            self.store.quiz_clear(group_id)
            new_pts = self.store.add_points(group_id, user_id, int(cfg.quizReward), 'quiz')
            self._send(group_id,
                       f'✅ {sender} 答对啦！答案是 {letters[correct_idx]}. {q["options"][correct_idx]}'
                       f' · 积分 +{int(cfg.quizReward)}（现在 {new_pts} 积分）',
                       user_id)
            self._log('info', f'玩法·答题: {sender} 答对 qid={active["qid"]}')
        else:
            self._send(group_id, f'❌ {sender} 答错了，再想想～', user_id)

    # ------------------------------------------------------------------
    # 14. 抽奖
    # ------------------------------------------------------------------
    def _cmd_lottery(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        cfg = self.config
        u = self.store.get_user(group_id, user_id) or {}
        today = _day()
        if u.get('last_lottery') == today:
            self._send(group_id, f'{sender} 今天已经抽过奖啦，明天再来～', user_id)
            return
        self.store.update_user(group_id, user_id, last_lottery=today)
        self._bump_play_task(group_id, user_id)
        if random.random() < 0.05:
            prize = int(cfg.lotteryJackpot)
            new_pts = self.store.add_points(group_id, user_id, prize, 'lottery_jackpot')
            self._send(group_id, f'🎉🎉 {sender} 爆大奖啦！抽奖 +{prize} 积分（现在 {new_pts} 积分）', user_id)
            self._log('info', f'玩法·抽奖: {sender} 大奖 +{prize}')
        else:
            prize = random.randint(int(cfg.lotteryMin), int(cfg.lotteryMax))
            new_pts = self.store.add_points(group_id, user_id, prize, 'lottery')
            self._send(group_id, f'🎰 {sender} 抽奖结果：+{prize} 积分（现在 {new_pts} 积分）', user_id)

    # ------------------------------------------------------------------
    # 15. 称号
    # ------------------------------------------------------------------
    def _cmd_title(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        cfg = self.config
        u = self.store.get_user(group_id, user_id) or {}
        owned = [t for t in str(u.get('titles') or '').split(',') if t]
        name = (rest or '').strip()
        if not name:
            lines = [f'【称号】当前：{u.get("title") or "（无）"}',
                     f'已拥有：{"、".join(owned) or "无"}',
                     f'商店可购买：{"、".join(cfg.title_list()) or "暂无"}（{int(cfg.titlePrice)} 积分/个）',
                     '发 /称号 名称 装备已拥有的称号']
            self._send(group_id, '\n'.join(lines), user_id)
            return
        if name in ('卸下', '取消', '无', '清空', 'off'):
            self.store.update_user(group_id, user_id, title='')
            self._send(group_id, f'已卸下称号，{sender} 现在变回普通群友啦。', user_id)
            return
        if name not in owned:
            self._send(group_id, f'{sender} 还没有称号「{name}」，去 /商店 买一个吧～', user_id)
            return
        self.store.update_user(group_id, user_id, title=name)
        self._send(group_id, f'🏷️ {sender} 装备了称号「{name}」', user_id)

    # ------------------------------------------------------------------
    # 16. 帮助
    # ------------------------------------------------------------------
    def _cmd_help(self, group_id: str, user_id: str, sender: str, rest: str) -> None:
        cfg = self.config
        help_cmds = ' / '.join(dict.fromkeys(
            t for t in (cfg.helpTrigger, cfg.helpAlias) if t))
        lines = [
            f'【群玩法帮助】（发送 {help_cmds} 可再次查看）',
            f'{cfg.signTrigger} 每日签到（连签有加成）',
            f'{cfg.pointsTrigger} 查积分/等级/排名 · {cfg.profileTrigger} 个人资料',
            f'{cfg.taskTrigger} 每日任务 · {cfg.claimTrigger} 领取奖励',
            f'{cfg.shopTrigger} 积分商店 · {cfg.buyTrigger} 补签卡/翻倍卡/称号 名称',
            f'{cfg.makeupTrigger} 补签 · {cfg.doubleTrigger} 使用翻倍卡',
            f'{cfg.fortuneTrigger} 今日运势 · {cfg.rankTrigger} 排行榜（可加「连签」「好感」）',
            f'{cfg.rpsTrigger} 石头|剪刀|布 · {cfg.diceTrigger} 掷骰子',
            f'{cfg.redpacketTrigger} 总积分 个数 · {cfg.grabTrigger} 抢红包',
            f'{cfg.quizTrigger} 开始答题 · {cfg.answerTrigger} 选项',
            f'{cfg.lotteryTrigger} 每日抽奖 · {cfg.titleTrigger} 称号',
        ]
        self._send(group_id, '\n'.join(lines), user_id)
