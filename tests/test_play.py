"""玩法中心（签到 / 积分 / 商店 / 任务 / 小游戏）单元与集成测试。

全程使用临时 play.db，不碰真实数据文件；不联网。
"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from aafm_qq.config import PlayConfig
from aafm_qq.play import Play, PlayStore, QUIZ_BANK, _day

FAILS = []


def check(name, cond, detail=''):
    print('  %s %-46s %s' % ('OK  ' if cond else 'FAIL', name, detail))
    if not cond:
        FAILS.append(name)


def make_play(cfg=None):
    tmp = tempfile.mkdtemp()
    store = PlayStore(os.path.join(tmp, 'play.db'))
    cfg = cfg or PlayConfig()
    cfg.validate()
    sent = []

    def send_group(gid, text, at=''):
        sent.append((gid, text, at))
        return True

    play = Play(cfg, send_group, lambda lv, m: None, affinity=None, store=store)
    return play, store, sent, cfg


def cmd(play, text, uid='1001', name='小明', gid='90001'):
    play.handle(text, gid, uid, name)


def main() -> int:
    print('1) 签到 / 连签 / 同日重复 / 翻倍卡')
    play, store, sent, cfg = make_play()
    cmd(play, '/签到')
    check('首次签到成功', '签到成功' in sent[-1][1], sent[-1][1])
    u = store.get_user('90001', '1001')
    check('首次签到 +10 分', u['points'] == 10, str(u['points']))
    check('首次连签 1 天', u['streak'] == 1 and u['last_sign'] == _day())
    cmd(play, '/签到')
    check('当天重复签到提示已签', '已经签过' in sent[-1][1], sent[-1][1])
    check('重复签到不加分', store.get_user('90001', '1001')['points'] == 10)

    # 构造昨天签过、连签 2 天的状态 → 今天签到应为 10 + 2*(3-1)=14
    store.update_user('90001', '1001', last_sign=_day(-1), streak=2, points=100)
    cmd(play, '/签到')
    u = store.get_user('90001', '1001')
    check('连签加成计算 (+14)', u['points'] == 114 and u['streak'] == 3, str(u['points']))
    check('消息包含连签提示', '连签 3 天' in sent[-1][1], sent[-1][1])

    # 翻倍卡
    store.update_user('90001', '1001', double=1, double_on=0)
    cmd(play, '/翻倍卡')
    check('使用翻倍卡', store.get_user('90001', '1001')['double_on'] == 1
          and store.get_user('90001', '1001')['double'] == 0, sent[-1][1])
    store.update_user('90001', '1001', last_sign=_day(-1), streak=3, points=0)
    cmd(play, '/签到')
    u = store.get_user('90001', '1001')
    check('翻倍卡使签到 ×2 (10+3*2=16*2=32)', u['points'] == 32 and u['double_on'] == 0,
          str(u['points']))
    store.update_user('90001', '1001', double=0)
    cmd(play, '/翻倍卡')
    check('没有翻倍卡时提示购买', '没有翻倍卡' in sent[-1][1], sent[-1][1])

    print('2) 积分 / 资料 / 排行榜')
    cmd(play, '/积分')
    check('积分查询含等级与排名', '积分：' in sent[-1][1] and '排名' in sent[-1][1], sent[-1][1])
    cmd(play, '/我的')
    check('个人资料含连签与卡券', '连签' in sent[-1][1] and '补签卡' in sent[-1][1], sent[-1][1])
    cmd(play, '/排行榜', '1002', '小红')
    check('空榜 / 自身记录', '积分排行榜' in sent[-1][1], sent[-1][1])
    cmd(play, '/排行榜 连签')
    check('连签榜', '连签排行榜' in sent[-1][1], sent[-1][1])

    print('3) 每日任务 / 领取')
    play2, store2, sent2, cfg2 = make_play()
    for i in range(cfg2.taskChatTarget):
        play2.observe('90001', '2001', '小红')
    play2.handle('/任务', '90001', '2001', '小红')
    check('任务页列出三项', '每日任务' in sent2[-1][1] and '群聊' in sent2[-1][1], sent2[-1][1])
    cmd(play2, '/领取', '2001', '小红')
    check('只能领已完成任务（群聊）', '已领取' in sent2[-1][1] and '群聊' in sent2[-1][1], sent2[-1][1])
    chat_pts = min(cfg2.chatPoints * cfg2.taskChatTarget, cfg2.chatPointsDailyCap)
    check('群聊任务奖励到账', store2.get_user('90001', '2001')['points'] == cfg2.taskChatReward + chat_pts,
          str(store2.get_user('90001', '2001')['points']))
    cmd(play2, '/领取', '2001', '小红')
    check('未完成任务不可重复领取', '没有可领取' in sent2[-1][1], sent2[-1][1])
    cmd(play2, '/签到', '2001', '小红')
    cmd(play2, '/骰子', '2001', '小红')
    cmd(play2, '/领取', '2001', '小红')
    u2 = store2.get_user('90001', '2001')
    check('一键领取剩余两项任务', '已领取' in sent2[-1][1] and '签到' in sent2[-1][1]
          and '玩法' in sent2[-1][1], sent2[-1][1])
    cmd(play2, '/领取', '2001', '小红')
    check('重复领取被拒', '没有可领取' in sent2[-1][1], sent2[-1][1])

    print('4) 商店 / 购买 / 称号')
    play3, store3, sent3, cfg3 = make_play()
    store3.ensure_user('90001', '3001', '阿花')
    store3.add_points('90001', '3001', 500, 'test')
    cmd(play3, '/商店', '3001', '阿花')
    check('商店列表', '积分商店' in sent3[-1][1] and '补签卡' in sent3[-1][1], sent3[-1][1])
    cmd(play3, '/购买 补签卡', '3001', '阿花')
    check('买补签卡', store3.get_user('90001', '3001')['makeup'] == 1
          and store3.get_user('90001', '3001')['points'] == 500 - cfg3.makeupPrice, sent3[-1][1])
    cmd(play3, '/购买 翻倍卡', '3001', '阿花')
    check('买翻倍卡', store3.get_user('90001', '3001')['double'] == 1)
    cmd(play3, '/购买 称号 锦鲤', '3001', '阿花')
    u3 = store3.get_user('90001', '3001')
    check('买称号', '锦鲤' in u3['titles'] and u3['points'] == 500 - 30 - 50 - 100, str(u3['points']))
    cmd(play3, '/称号 锦鲤', '3001', '阿花')
    check('装备称号', store3.get_user('90001', '3001')['title'] == '锦鲤', sent3[-1][1])
    cmd(play3, '/称号 不存在', '3001', '阿花')
    check('未拥有称号不可装备', '还没有称号' in sent3[-1][1], sent3[-1][1])
    cmd(play3, '/称号', '3001', '阿花')
    check('称号列表', '当前：锦鲤' in sent3[-1][1], sent3[-1][1])
    cmd(play3, '/购买 不存在的东西', '3001', '阿花')
    check('未知商品提示', '没这个商品' in sent3[-1][1], sent3[-1][1])
    store3.ensure_user('90001', '3002', '穷鬼')
    store3.update_user('90001', '3002', points=5)
    cmd(play3, '/购买 补签卡', '3002', '穷鬼')
    check('积分不足不能买', '积分不够' in sent3[-1][1], sent3[-1][1])

    print('5) 补签卡')
    play4, store4, sent4, _ = make_play()
    store4.ensure_user('90001', '4001', '老六')
    store4.update_user('90001', '4001', last_sign=_day(-2), streak=4, makeup=1,
                       total_sign=4, points=50)
    cmd(play4, '/补签', '4001', '老六')
    u4 = store4.get_user('90001', '4001')
    check('补签延续连签', u4['last_sign'] == _day(-1) and u4['streak'] == 5 and u4['makeup'] == 0,
          sent4[-1][1])
    cmd(play4, '/补签', '4001', '老六')
    check('补签后提示无需补签', '已经签过' in sent4[-1][1], sent4[-1][1])
    store4.ensure_user('90001', '4002', '无卡')
    store4.update_user('90001', '4002', last_sign=_day(-2), makeup=0)
    cmd(play4, '/补签', '4002', '无卡')
    check('无补签卡提示购买', '没有补签卡' in sent4[-1][1], sent4[-1][1])

    print('6) 运势')
    play5, store5, sent5, _ = make_play()
    cmd(play5, '/运势', '5001', '阿运')
    first = sent5[-1][1]
    p1 = store5.get_user('90001', '5001')['points']
    check('运势输出完整', '今日运势' in first and '幸运色' in first and '宜：' in first, first)
    check('首次运势有积分', p1 >= 1, str(p1))
    cmd(play5, '/运势', '5001', '阿运')
    check('同日重复不加分', store5.get_user('90001', '5001')['points'] == p1)
    check('同日签文一致', sent5[-1][1].split('\n')[1] == first.split('\n')[1])

    print('7) 猜拳 / 骰子 / 抽奖')
    play6, store6, sent6, cfg6 = make_play()
    store6.ensure_user('90001', '6001', '赌神')
    store6.update_user('90001', '6001', points=100)
    cmd(play6, '/猜拳 石头', '6001', '赌神')
    msg = sent6[-1][1]
    pts = store6.get_user('90001', '6001')['points']
    check('猜拳结果与积分一致',
          ('你赢了' in msg and pts == 105) or ('你输了' in msg and pts == 95)
          or ('平局' in msg and pts == 100), msg)
    cmd(play6, '/猜拳 布', '6001', '赌神')  # 3 秒冷却内会被挡
    check('猜拳冷却生效', '太快' in sent6[-1][1], sent6[-1][1])
    cmd(play6, '/骰子', '6001', '赌神')
    check('骰子输出点数', '你掷出了' in sent6[-1][1], sent6[-1][1])
    cmd(play6, '/猜拳 不知道', '6002', '路人')
    check('猜拳参数错误提示', '用法' in sent6[-1][1], sent6[-1][1])

    play7, store7, sent7, cfg7 = make_play()
    store7.ensure_user('90001', '7001', '欧皇')
    store7.update_user('90001', '7001', points=0)
    cmd(play7, '/抽奖', '7001', '欧皇')
    l1 = store7.get_user('90001', '7001')['points']
    check('抽奖至少保底', l1 >= cfg7.lotteryMin, sent7[-1][1])
    cmd(play7, '/抽奖', '7001', '欧皇')
    check('每日抽奖一次', '已经抽过' in sent7[-1][1]
          and store7.get_user('90001', '7001')['points'] == l1, sent7[-1][1])

    print('8) 红包')
    play8, store8, sent8, cfg8 = make_play()
    store8.ensure_user('90001', '8001', '土豪')
    store8.update_user('90001', '8001', points=100)
    cmd(play8, '/红包 50 2', '8001', '土豪')
    check('发红包扣款', store8.get_user('90001', '8001')['points'] == 50, sent8[-1][1])
    cmd(play8, '/抢红包', '8001', '土豪')
    check('不能抢自己的红包', '手慢了' in sent8[-1][1], sent8[-1][1])
    cmd(play8, '/抢红包', '8002', '路人甲')
    m = sent8[-1][1]
    check('路人甲抢到红包', '抢到了' in m, m)
    cmd(play8, '/抢红包', '8002', '路人甲')
    check('同一人不能重复抢', '手慢了' in sent8[-1][1], sent8[-1][1])
    cmd(play8, '/抢红包', '8003', '路人乙')
    check('红包抢光', '抢光' in sent8[-1][1], sent8[-1][1])
    total_got = (store8.get_user('90001', '8002')['points']
                 + store8.get_user('90001', '8003')['points'])
    check('红包总发放 = 50', total_got == 50, str(total_got))
    cmd(play8, '/红包 5 1', '8001', '土豪')
    check('红包低于最低额度被拒', '最少' in sent8[-1][1], sent8[-1][1])
    cmd(play8, '/红包 100 0', '8001', '土豪')
    check('红包个数校验', '个数' in sent8[-1][1], sent8[-1][1])

    print('9) 答题')
    play9, store9, sent9, cfg9 = make_play()
    cmd(play9, '/答题', '9001', '学霸')
    msg = sent9[-1][1]
    q = QUIZ_BANK[0]
    check('出题成功', '【答题】' in msg, msg)
    active = store9.quiz_get('90001')
    check('题目已入库', active is not None and 0 <= active['qid'] < len(QUIZ_BANK))
    right = QUIZ_BANK[int(active['qid'])]['a']
    wrong = (right + 1) % len(QUIZ_BANK[int(active['qid'])]['options'])
    cmd(play9, '/答案 %s' % chr(65 + wrong), '9001', '学霸')
    check('答错提示', '答错了' in sent9[-1][1], sent9[-1][1])
    check('答错保留题目', store9.quiz_get('90001') is not None)
    cmd(play9, '/答案 %s' % chr(65 + right), '9001', '学霸')
    check('答对得奖励', '答对' in sent9[-1][1]
          and store9.get_user('90001', '9001')['points'] == cfg9.quizReward, sent9[-1][1])
    check('答对后题目清空', store9.quiz_get('90001') is None)
    cmd(play9, '/答案 A', '9001', '学霸')
    check('无题时提示', '没有正在进行' in sent9[-1][1], sent9[-1][1])

    print('10) 帮助 / 持久化 / 关闭开关')
    cmd(play9, '/玩法', '9001', '学霸')
    help_txt = sent9[-1][1]
    check('帮助列出主要命令', '群玩法帮助' in help_txt and '/签到' in help_txt
          and '/猜拳' in help_txt and '/红包' in help_txt, help_txt[:60])
    before = len(sent9)
    cmd(play9, '/帮助', '9002', '新人')
    check('/帮助 别名同样可用', len(sent9) == before + 1
          and '群玩法帮助' in sent9[-1][1], sent9[-1][1][:60])
    cmd(play9, '/帮助', '9003', '新人')
    check('帮助提示再次查看方式', '/帮助' in sent9[-1][1].splitlines()[0],
          sent9[-1][1].splitlines()[0])

    play9.store.close()
    store_re = PlayStore(store9.path)
    check('数据持久化（重新打开 DB）',
          store_re.get_user('90001', '9001')['points'] == cfg9.quizReward)
    store_re.close()

    cfg_off = PlayConfig(enabled=False)
    play_off, _, sent_off, _ = make_play(cfg_off)
    check('关闭后不消费消息', play_off.handle('/签到', '90001', '1', '甲') is False
          and not sent_off)

    print('11) Interactions 集成（点歌/好感度不影响玩法）')
    from aafm_qq.config import AppConfig
    from aafm_qq.interactions import Interactions
    cfg_i = AppConfig()
    cfg_i.affinity.persist = False
    cfg_i.song.enabled = False
    cfg_i.misc.videoEnabled = False
    tmp_i = tempfile.mkdtemp()
    store_i = PlayStore(os.path.join(tmp_i, 'play.db'))
    out_i = []
    it = Interactions(cfg_i, lambda g, t, a='': (out_i.append(t) or True),
                      lambda *a, **k: True, lambda lv, m: None, play_store=store_i)
    ev = {'content': '/签到', 'groupId': '777', 'sender': '小测', 'senderId': '42'}
    handled = it.handle(ev)
    check('Interactions 消费 [签到]', handled and any('签到成功' in x for x in out_i),
          out_i[-1] if out_i else '')
    check('同时触发好感度签到', it.affinity.score('777', '42') > cfg_i.affinity.start,
          str(it.affinity.score('777', '42')))
    ev2 = {'content': '今天天气不错', 'groupId': '777', 'sender': '小测', 'senderId': '42'}
    check('普通消息不被消费', it.handle(ev2) is False)
    check('普通消息累计聊天积分/任务',
          store_i.get_user('777', '42')['points'] >= cfg_i.play.chatPoints)
    store_i.close()

    print()
    if FAILS:
        print('FAILED %d: %s' % (len(FAILS), FAILS))
        return 1
    print('全部通过')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
