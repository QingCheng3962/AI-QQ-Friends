"""Group interactions that go beyond chatting.

Currently three are handled here, all triggered by a message that **starts with**
a configurable word (same convention as the AI trigger):

- 点歌 (``[点歌] 歌名``): search a song and post an OneBot music card.
- 视频推荐 (``[视频推荐]``): post a batch of Bilibili videos (source is configurable).
- 好感度 (``[好感度]``): show the sender how much the bot likes them.
- 签到 (``[签到]``): once-a-day bonus affinity (ignores the daily chat cap).

Handled messages are consumed here and never reach the chat AI, so the large
model does not also "answer" a command. This class also owns the :class:`Affinity`
store, which the AI bot uses to colour its persona.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Callable, Optional

from . import song
from .affinity import Affinity
from .config import AppConfig
from .play import Play


def _after_trigger(content: str, trigger: str) -> Optional[str]:
    """Return the text after ``trigger`` when the message starts with it."""
    t = (trigger or '').strip()
    if not t:
        return None
    m = re.match(r'^\s*' + re.escape(t), content, re.IGNORECASE)
    if not m:
        return None
    return content[m.end():].strip()


class Interactions:
    def __init__(self, config: AppConfig,
                 send_group: Callable[[str, str, str], bool],
                 send_music: Callable[..., bool],
                 on_log: Callable[[str, str], None],
                 play_store=None) -> None:
        self.config = config
        self._send_group = send_group     # (groupId, text, atSender) -> bool
        self._send_music = send_music     # (**card kwargs) -> bool
        self._log = on_log                # (level, message)
        self.affinity = Affinity(config.affinity, on_log)
        # 玩法中心：签到 / 积分 / 商店 / 任务 / 小游戏（数据存 play.db）
        self.play = Play(config.play, self._play_send, on_log,
                         affinity=self.affinity, store=play_store)
        # 玩法签到自带的好感度签到也要尊重单群覆盖里的「启用每日签到」
        self.play.checkin_gate = lambda gid: bool(
            self._effective('group', gid, 'affinity').checkinEnabled)
        self._last_song_at: dict = {}
        # 视频推荐：**全服共用**冷却（谁的请求都算），以及每个来源「最近推过」的 id
        self._video_last_at: float = 0.0
        self._video_seen: dict = {}
        self._lock = threading.Lock()
        # 单群 / 单私聊覆盖配置（aafm_qq.scopes.ScopeStore）
        self._scopes = None

    def attach_scopes(self, scopes) -> None:
        self._scopes = scopes

    def _effective(self, kind: str, scope_id: str, section: str):
        """某群在某段上的生效配置（无覆盖时返回全局对象本身）。"""
        base = {'song': self.config.song, 'misc': self.config.misc,
                'affinity': self.config.affinity}[section]
        if self._scopes is None or not scope_id:
            return base
        try:
            return self._scopes.effective(base, kind, scope_id, section)
        except Exception:  # noqa: BLE001
            return base

    def load(self, config: AppConfig) -> None:
        """Re-point at a freshly validated config (GUI mutates it in place)."""
        self.config = config
        self.affinity.config = config.affinity
        self.play.load(config.play)

    def _play_send(self, group_id: str, text: str, at_sender: str = '') -> bool:
        """玩法中心发群消息（复用统一的发送回调，签名兼容 send_group）。"""
        return self._send_group(group_id, text, at_sender)

    # ------------------------------------------------------------------
    def handle(self, ev: dict) -> bool:
        """Try to consume a group message. True when it was a command."""
        content = (ev.get('content') or '').strip()
        group_id = str(ev.get('groupId') or '')
        if not content or not group_id:
            return False
        sender = ev.get('sender') or '群友'
        sender_id = str(ev.get('senderId') or '')

        # 该群的生效配置（单群可覆盖点歌 / 视频 / 好感度 / 签到的开关）
        song_cfg = self._effective('group', group_id, 'song')
        misc_cfg = self._effective('group', group_id, 'misc')
        aff_cfg = self._effective('group', group_id, 'affinity')

        # 玩法中心：先记录聊天积分 / 任务进度，再尝试匹配它的命令
        try:
            self.play.observe(group_id, sender_id, sender)
        except Exception:  # noqa: BLE001
            pass

        if song_cfg.enabled:
            keyword = _after_trigger(content, song_cfg.trigger)
            if keyword is not None:
                self._on_song(group_id, sender_id, keyword, ev, song_cfg)
                return True

        if misc_cfg.videoEnabled and _after_trigger(content, misc_cfg.videoTrigger) is not None:
            self._on_video(group_id, sender, sender_id, misc_cfg)
            return True

        # 玩法中心（签到 / 积分 / 商店 / 任务 / 小游戏）
        try:
            if self.play.handle(content, group_id, sender_id, sender):
                return True
        except Exception as e:  # noqa: BLE001
            self._log('error', '玩法中心出错: ' + str(e))

        # 玩法中心关闭时，仍保留只加好感度的旧版签到
        if (not self.play.enabled and aff_cfg.checkinEnabled
                and _after_trigger(content, aff_cfg.checkinTrigger) is not None):
            self._on_checkin(group_id, sender, sender_id)
            return True
        if aff_cfg.enabled and _after_trigger(content, aff_cfg.queryTrigger) is not None:
            self._on_affinity(group_id, sender, sender_id)
            return True
        return False

    # ------------------------------------------------------------------
    # 点歌
    # ------------------------------------------------------------------
    def _on_song(self, group_id: str, sender_id: str, keyword: str, ev: dict,
                 cfg=None) -> None:
        cfg = cfg or self.config.song
        now = time.time()
        cooldown = int(cfg.cooldownSeconds or 0)
        with self._lock:
            if cooldown and now - self._last_song_at.get(group_id, 0) < cooldown:
                return
            self._last_song_at[group_id] = now
        if not keyword:
            self._send_group(
                group_id,
                f'想听什么？发送「{cfg.trigger} 歌名」，例如 {cfg.trigger} 起风了',
                sender_id)
            return
        threading.Thread(target=self._do_song,
                         args=(group_id, sender_id, keyword, ev, cfg),
                         daemon=True).start()

    def _do_song(self, group_id: str, sender_id: str, keyword: str, ev: dict,
                 cfg=None) -> None:
        cfg = cfg or self.config.song
        gname = ev.get('groupName') or group_id
        self._log('info', f'[{gname}] 点歌: {keyword}')
        try:
            hit = song.search(keyword, cfg.platform, timeout=cfg.timeoutSeconds,
                              cookie=cfg.neteaseCookie,
                              log=lambda m: self._log('warn', '点歌 · ' + m))
        except Exception as e:  # noqa: BLE001
            self._log('error', '点歌出错: ' + str(e))
            hit = None
        if not hit:
            self._send_group(group_id, f'没搜到「{keyword}」，换个关键词试试～', sender_id)
            return
        try:
            ok = self._send_music(group_id, **hit.card())
        except Exception as e:  # noqa: BLE001
            self._log('error', '点歌发送出错: ' + str(e))
            ok = False
        if ok:
            self._log('info', f'[{gname}] 已发送音乐卡片: {hit.label()}')
            return
        self._log('warn', f'[{gname}] 音乐卡片发送失败: {hit.label()}')
        link = hit.page_url or hit.audio_url
        tail = f'：{link}' if link else ''
        self._send_group(group_id, f'找到《{hit.label()}》了，但卡片没发出去{tail}', sender_id)

    # ------------------------------------------------------------------
    # 视频推荐（群里推一批 B 站视频；全服共用冷却，冷却过后再点会换一批新的）
    # ------------------------------------------------------------------
    def _on_video(self, group_id: str, player: str, sender_id: str,
                  cfg=None) -> None:
        cfg = cfg or self.config.misc
        if not cfg.videoEnabled:
            return
        if (cfg.videoSource or '') == 'fav' and not (cfg.biliCookie or '').strip():
            self._send_group(
                group_id,
                '【视频推荐】现在是「我的收藏夹」来源，但还没配 B 站 Cookie，'
                '先在「杂项」页填一下 SESSDATA 就能用~',
                sender_id)
            return
        now = time.time()
        cool = float(cfg.videoCooldownSeconds or 0)
        with self._lock:
            last = self._video_last_at
            if cool and last and now - last < cool:
                wait = int(cool - (now - last)) + 1
                text = (cfg.videoCoolText.replace('{wait}', str(wait))
                        .replace('{player}', player))
                send_now = True
            else:
                self._video_last_at = now
                send_now = False
        if send_now:
            self._send_group(group_id, text, sender_id)
            return
        self._log('info', f'[视频推荐] {player} 要推荐（{cfg.source_name()}，正在抓一批新的）')
        threading.Thread(target=self._video_worker,
                         args=(group_id, player, sender_id, cfg), daemon=True).start()

    def _video_worker(self, group_id: str, player: str, sender_id: str,
                      cfg=None) -> None:
        from . import bilibili
        cfg = cfg or self.config.misc
        source = cfg.videoSource or 'anime'
        # 换收藏夹就当换了个来源，别把上一个夹子的「推过」记录带过来
        seen_key = source if source != 'fav' else 'fav:%d' % int(cfg.biliFavMediaId or 0)
        count = int(cfg.videoCount or 5)
        used = list(self._video_seen.get(seen_key) or [])
        items = []
        why = ''
        try:
            items, why = bilibili.recommend_ex(source, count, exclude=used,
                                               cookie=cfg.biliCookie,
                                               media_id=cfg.biliFavMediaId)
        except Exception as e:  # noqa: BLE001
            why = f'{type(e).__name__}: {e}'
            items = []
        if not items:
            self._log('warn', f'[视频推荐] 抓取失败（{cfg.source_name()}）：{why}')
            self._send_group(group_id, cfg.videoFailText.replace('{player}', player), sender_id)
            return
        self._video_seen[seen_key] = (used + [str(x.get('id')) for x in items])[-60:]
        head = (cfg.videoTitle.replace('{player}', player)
                .replace('{count}', str(len(items)))
                .replace('{source}', cfg.source_name()))
        self._send_group(group_id, head, sender_id)
        for i, it in enumerate(items, 1):
            line = (cfg.videoItemText
                    .replace('{index}', str(i))
                    .replace('{title}', it.get('title') or '')
                    .replace('{owner}', it.get('owner') or '')
                    .replace('{link}', it.get('link') or ''))
            line = ' '.join(line.split())
            if len(line) > 200:
                line = line[:196] + '… ' + (it.get('link') or '')
            self._send_group(group_id, line)
            time.sleep(0.4)
        self._log('info', f'[视频推荐] 已在群里推 {len(items)} 条'
                          f'（{cfg.source_name()}，{player} 点的）')

    # ------------------------------------------------------------------
    # 好感度
    # ------------------------------------------------------------------
    def _on_checkin(self, group_id: str, sender: str, sender_id: str) -> None:
        try:
            res = self.affinity.checkin(group_id, sender_id, sender)
        except Exception as e:  # noqa: BLE001
            self._log('error', '签到出错: ' + str(e))
            return
        if res is None:
            self._send_group(group_id, f'{sender} 今天已经签过到啦，明天再来～', sender_id)
            return
        text = (f'{sender} 签到成功！好感度 +{res["gained"]}，'
                f'现在 {res["score"]}（{res["title"]}），已连签 {res["streak"]} 天。')
        self._send_group(group_id, text, sender_id)
        self._log('info', f'签到: {sender} +{res["gained"]} -> {res["score"]}')

    def _on_affinity(self, group_id: str, sender: str, sender_id: str) -> None:
        try:
            text = self.affinity.card(group_id, sender_id, sender)
        except Exception as e:  # noqa: BLE001
            self._log('error', '好感度查询出错: ' + str(e))
            return
        self._send_group(group_id, text, sender_id)
