"""与 UI 无关的配置装配层。

把「控件 ↔ 配置对象」的往返逻辑从 GUI 里剥离出来，好处：

- tkinter 版（``gui.py``）和 Flet 版（``flet_app.py``）共享同一套字段映射，
  不会出现「两个界面存出来的 config.json 不一致」。
- 字段清单集中在 :data:`FIELD_SPECS`，新增配置项只改一处。
- GUI 层只负责「把字符串读进 dict / 把 dict 灌进控件」，不再手写 130 行赋值。

约定：GUI 侧维护一个 ``{字段路径: 值}`` 的扁平 dict（值都是字符串/布尔），
用 :func:`apply_form` 写回配置对象，用 :func:`read_form` 从配置对象读出来。
"""
from __future__ import annotations

from dataclasses import fields
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import AiConfig, AppConfig


def _to_bool(v: Any) -> bool:
    return bool(v)


def _to_int(default: int) -> Callable[[Any], int]:
    def conv(v: Any) -> int:
        try:
            return int(str(v).strip())
        except (TypeError, ValueError):
            return default
    return conv


def _to_float(default: float) -> Callable[[Any], float]:
    def conv(v: Any) -> float:
        try:
            return float(str(v).strip())
        except (TypeError, ValueError):
            return default
    return conv


def _to_str(v: Any) -> str:
    return str(v if v is not None else '')


def _to_lines(v: Any) -> List[str]:
    """多行文本 → 字符串列表（黑名单 / 违禁词）。"""
    return [ln.strip() for ln in _to_str(v).splitlines() if ln.strip()]


#: ``(section, field, kind)``；kind 决定怎么转换
FIELD_SPECS: List[Tuple[str, str, Callable[[Any], Any]]] = [
    # ---- ai ----
    ('ai', 'provider', _to_str),
    ('ai', 'baseUrl', _to_str),
    ('ai', 'apiKey', _to_str),
    ('ai', 'model', _to_str),
    ('ai', 'temperature', _to_float(0.8)),
    ('ai', 'maxTokens', _to_int(512)),
    ('ai', 'timeoutSeconds', _to_int(30)),
    ('ai', 'retryCount', _to_int(1)),
    ('ai', 'systemPrompt', _to_str),
    ('ai', 'mentionReply', _to_bool),
    ('ai', 'triggerEnabled', _to_bool),
    ('ai', 'triggerWord', _to_str),
    ('ai', 'triggerRegex', _to_str),
    ('ai', 'autoReply', _to_bool),
    ('ai', 'autoReplyChance', _to_int(100)),
    ('ai', 'atReply', _to_bool),
    ('ai', 'quoteReply', _to_bool),
    ('ai', 'privateReplyEnabled', _to_bool),
    ('ai', 'privateAlwaysReply', _to_bool),
    ('ai', 'stripTrigger', _to_bool),
    ('ai', 'contextEnabled', _to_bool),
    ('ai', 'contextLength', _to_int(40)),
    ('ai', 'contextTokenBudget', _to_int(1200)),
    ('ai', 'maxReplyMessages', _to_int(2)),
    ('ai', 'maxCharsPerMessage', _to_int(120)),
    ('ai', 'cooldownSeconds', _to_int(5)),
    ('ai', 'searchEnabled', _to_bool),
    ('ai', 'searchProvider', _to_str),
    ('ai', 'searchMode', _to_str),
    ('ai', 'searchKeywords', _to_str),
    ('ai', 'searchMaxResults', _to_int(5)),
    ('ai', 'searchTimeoutSeconds', _to_int(12)),
    ('ai', 'searchApiUrl', _to_str),
    ('ai', 'searchApiKey', _to_str),
    # ---- song ----
    ('song', 'enabled', _to_bool),
    ('song', 'trigger', _to_str),
    ('song', 'platform', _to_str),
    ('song', 'cooldownSeconds', _to_int(4)),
    ('song', 'timeoutSeconds', _to_int(8)),
    ('song', 'neteaseCookie', _to_str),
    # ---- affinity ----
    ('affinity', 'enabled', _to_bool),
    ('affinity', 'start', _to_int(20)),
    ('affinity', 'maximum', _to_int(100)),
    ('affinity', 'gainPerChat', _to_int(2)),
    ('affinity', 'dailyCap', _to_int(20)),
    ('affinity', 'queryTrigger', _to_str),
    ('affinity', 'promptHint', _to_bool),
    ('affinity', 'persist', _to_bool),
    ('affinity', 'checkinEnabled', _to_bool),
    ('affinity', 'checkinTrigger', _to_str),
    ('affinity', 'checkinGain', _to_int(5)),
    # ---- poke ----
    ('poke', 'enabled', _to_bool),
    ('poke', 'pokeBack', _to_bool),
    ('poke', 'pokeBackChance', _to_int(100)),
    ('poke', 'proactive', _to_bool),
    ('poke', 'affinityThreshold', _to_int(60)),
    ('poke', 'proactiveChance', _to_int(15)),
    ('poke', 'cooldownSeconds', _to_int(120)),
    # ---- requests ----
    ('requests', 'enabled', _to_bool),
    ('requests', 'friend', _to_bool),
    ('requests', 'groupInvite', _to_bool),
    ('requests', 'groupJoin', _to_bool),
    ('requests', 'respectGroupFilter', _to_bool),
    # ---- misc（视频推荐 + B 站）----
    ('misc', 'videoEnabled', _to_bool),
    ('misc', 'videoTrigger', _to_str),
    ('misc', 'videoSource', _to_str),
    ('misc', 'videoCount', _to_int(5)),
    ('misc', 'videoCooldownSeconds', _to_int(30)),
    ('misc', 'videoTitle', _to_str),
    ('misc', 'videoItemText', _to_str),
    ('misc', 'videoCoolText', _to_str),
    ('misc', 'videoFailText', _to_str),
    ('misc', 'biliCookie', _to_str),
    ('misc', 'biliFavMediaId', _to_int(0)),
    ('misc', 'biliFavName', _to_str),
    # ---- play（玩法中心：签到 / 积分 / 商店 / 任务 / 小游戏）----
    ('play', 'enabled', _to_bool),
    ('play', 'signTrigger', _to_str),
    ('play', 'pointsTrigger', _to_str),
    ('play', 'profileTrigger', _to_str),
    ('play', 'shopTrigger', _to_str),
    ('play', 'buyTrigger', _to_str),
    ('play', 'makeupTrigger', _to_str),
    ('play', 'doubleTrigger', _to_str),
    ('play', 'fortuneTrigger', _to_str),
    ('play', 'rankTrigger', _to_str),
    ('play', 'taskTrigger', _to_str),
    ('play', 'claimTrigger', _to_str),
    ('play', 'rpsTrigger', _to_str),
    ('play', 'diceTrigger', _to_str),
    ('play', 'redpacketTrigger', _to_str),
    ('play', 'grabTrigger', _to_str),
    ('play', 'quizTrigger', _to_str),
    ('play', 'answerTrigger', _to_str),
    ('play', 'lotteryTrigger', _to_str),
    ('play', 'titleTrigger', _to_str),
    ('play', 'helpTrigger', _to_str),
    ('play', 'helpAlias', _to_str),
    ('play', 'signBase', _to_int(10)),
    ('play', 'signStreakBonus', _to_int(2)),
    ('play', 'signStreakBonusCap', _to_int(10)),
    ('play', 'fortuneBonusMin', _to_int(1)),
    ('play', 'fortuneBonusMax', _to_int(5)),
    ('play', 'chatPoints', _to_int(1)),
    ('play', 'chatPointsDailyCap', _to_int(20)),
    ('play', 'taskChatTarget', _to_int(10)),
    ('play', 'taskChatReward', _to_int(6)),
    ('play', 'taskSignReward', _to_int(5)),
    ('play', 'taskPlayReward', _to_int(8)),
    ('play', 'makeupPrice', _to_int(30)),
    ('play', 'doublePrice', _to_int(50)),
    ('play', 'doubleMultiplier', _to_int(2)),
    ('play', 'titlePrice', _to_int(100)),
    ('play', 'titles', _to_str),
    ('play', 'rpsStake', _to_int(5)),
    ('play', 'diceReward', _to_int(5)),
    ('play', 'redpacketMin', _to_int(10)),
    ('play', 'redpacketMaxCount', _to_int(10)),
    ('play', 'redpacketExpireSeconds', _to_int(600)),
    ('play', 'quizReward', _to_int(15)),
    ('play', 'quizTimeoutSeconds', _to_int(60)),
    ('play', 'lotteryMin', _to_int(5)),
    ('play', 'lotteryMax', _to_int(30)),
    ('play', 'lotteryJackpot', _to_int(88)),
]

#: 需要按行拆成列表的字段（单独处理）
LINES_FIELDS = [
    ('ai', 'blockedWords'),
    ('ai', 'blacklist'),
]


def read_form(cfg: AppConfig) -> Dict[str, Any]:
    """把配置对象读成扁平 dict（供灌进控件）。"""
    out: Dict[str, Any] = {}
    for section, fname, _conv in FIELD_SPECS:
        sub = getattr(cfg, section)
        out['%s.%s' % (section, fname)] = getattr(sub, fname, None)
    # 黑名单在配置里是 [{'id','name'}]，控件里是每行一个 QQ 号
    out['ai.blacklist'] = '\n'.join(
        str(b.get('id', '')) for b in (cfg.ai.blacklist or [])
        if isinstance(b, dict) and b.get('id'))
    out['ai.blockedWords'] = '\n'.join(str(w) for w in (cfg.ai.blockedWords or []))
    return out


def apply_form(cfg: AppConfig, form: Dict[str, Any]) -> None:
    """把扁平 dict 写回配置对象（不调用 validate/save，由调用方决定）。"""
    for section, fname, conv in FIELD_SPECS:
        key = '%s.%s' % (section, fname)
        if key not in form:
            continue
        setattr(getattr(cfg, section), fname, conv(form[key]))
    # 两个「每行一项」的字段不在 FIELD_SPECS 里（类型是 list，需单独转换）
    if 'ai.blacklist' in form:
        cfg.ai.blacklist = [{'id': i, 'name': ''} for i in _to_lines(form['ai.blacklist'])]
    if 'ai.blockedWords' in form:
        cfg.ai.blockedWords = _to_lines(form['ai.blockedWords'])


# ----------------------------------------------------------------------
# 顶层（连接页）字段 —— 不含 ai/song/... 子配置
# ----------------------------------------------------------------------
def read_endpoint(cfg: AppConfig, framework: str) -> Dict[str, Any]:
    ep = cfg.napcat if framework == 'napcat' else cfg.snowluma
    return {
        'mode': ep.mode,
        'url': ep.url,
        'accessToken': ep.accessToken,
        'listenHost': ep.listenHost,
        'listenPort': str(ep.listenPort),
        'launcherPath': ep.launcherPath,
    }


def apply_endpoint(cfg: AppConfig, framework: str, form: Dict[str, Any]) -> None:
    ep = cfg.napcat if framework == 'napcat' else cfg.snowluma
    ep.mode = _to_str(form.get('mode', ep.mode)).strip() or 'forward'
    ep.url = _to_str(form.get('url', ep.url)).strip()
    ep.accessToken = _to_str(form.get('accessToken', ep.accessToken)).strip()
    ep.listenHost = _to_str(form.get('listenHost', ep.listenHost)).strip() or '0.0.0.0'
    ep.listenPort = _to_int(3002)(form.get('listenPort', ep.listenPort))
    ep.launcherPath = _to_str(form.get('launcherPath', ep.launcherPath)).strip()
    ep.validate()


def split_list(text: str) -> List[str]:
    """群号列表：英文/中文逗号、英文/中文分号、空白 都算分隔符。"""
    import re
    return [x for x in re.split(r'[,，;；\s]+', _to_str(text)) if x]


def ai_field_names() -> List[str]:
    """``AiConfig`` 的真实字段名（GUI 构建覆盖界面时用来校验）。"""
    return [f.name for f in fields(AiConfig)]


def section_field_names(section: str) -> List[str]:
    from .scopes import SECTIONS
    return [f.name for f in fields(SECTIONS[section])]
