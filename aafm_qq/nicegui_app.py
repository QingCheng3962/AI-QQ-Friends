"""NiceGUI 版 GUI（NiceGUI 3.x）。

替代 ``flet_app.py`` / ``gui.py``，业务层完全复用：

- :class:`~aafm_qq.controller.Controller` —— 引擎、AI、配置
- :class:`~aafm_qq.config_forms` —— 控件 ↔ 配置的字段映射（与 UI 无关）
- :class:`~aafm_qq.scopes.ScopeStore` —— 单群 / 单私聊覆盖配置

设计
----
- 单页应用 + 左侧 ``ui.left_drawer`` 导航，右侧内容区按当前页重建。
- 每页是一个 :class:`PageView` 子类，实现 ``build()`` / ``gather()``。
- 实时日志用 ``ui.timer`` 轮询 ``Controller.ui_queue``（沿用后台线程只入队、
  UI 线程只出队的模型）。
- ``App`` 由 ``app_state`` 持有，进程内单例（NiceGUI 的 page 之间共享它）。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from nicegui import app as ng_app
from nicegui import ui

from . import config_forms as cf
from .config import DEFAULT_BASE_URLS, AppConfig
from .controller import Controller
from .scopes import GROUP, PRIVATE, SECTIONS, ScopeStore

PROVIDERS = ['openai', 'deepseek', 'moonshot', 'anthropic', 'ollama']
VIDEO_SOURCE_KEYS = ['anime', 'home', 'hot', 'rank', 'fav']
VIDEO_SOURCE_LABELS = ['番剧追番榜', 'B 站首页推荐', 'B 站热门', 'B 站全站排行', '我的收藏夹']
SEARCH_PROVIDER_KEYS = ['duckduckgo', 'bing', 'custom']
SEARCH_PROVIDER_LABELS = ['DuckDuckGo（免费）', 'Bing（免费）', '自定义 JSON 接口']
SEARCH_MODE_KEYS = ['keywords', 'always']
SEARCH_MODE_LABELS = ['只在关键词命中时搜', '每次回复都搜']

SECTION_LABELS = {
    'ai': 'AI 源 / 提示词 / 触发',
    'song': '点歌',
    'affinity': '好感度 / 签到',
    'poke': '拍一拍',
    'requests': '自动同意',
    'misc': '视频推荐',
}


# ----------------------------------------------------------------------
# NiceGUI 启动补丁：受限环境（无命名管道权限）下进程池会 PermissionError
# ----------------------------------------------------------------------
def patch_nicegui_process_pool() -> None:
    """让 NiceGUI 在无法创建 ProcessPoolExecutor 时退化为单进程。

    NiceGUI 的 ``run.setup()`` 只捕获 ``NotImplementedError``；在某些受限
    环境（例如禁止命名管道的沙箱）会抛 ``PermissionError``，导致整个应用
    启动失败。这里补上，让程序总能起来。
    """
    import nicegui.run as ng_run
    if getattr(ng_run.setup, '_aiqq_patched', False):
        return
    from concurrent.futures import ProcessPoolExecutor

    def _safe_setup() -> None:
        try:
            ng_run.process_pool = ProcessPoolExecutor()
        except (NotImplementedError, PermissionError, OSError) as e:  # noqa: BLE001
            ng_run.process_pool = None
            print('[aiqq] 进程池不可用（%s），已退化为单进程模式。' % e)

    _safe_setup._aiqq_patched = True  # type: ignore[attr-defined]
    ng_run.setup = _safe_setup


# ----------------------------------------------------------------------
# 应用状态（进程内单例）
# ----------------------------------------------------------------------
class AppState:
    def __init__(self) -> None:
        self.ctl = Controller()
        self.scopes = ScopeStore(on_log=self.ctl._log)
        try:
            self.ctl.attach_scopes(self.scopes)
        except Exception:  # noqa: BLE001
            pass
        self._lock = threading.Lock()

    def save_all(self, forms: Dict[str, Any]) -> None:
        self.ctl.config.validate()
        self.ctl.config.save()
        self.scopes.save()
        self.ctl.reload_ai()


def get_state() -> AppState:
    state = getattr(ng_app, '_aiqq_state', None)
    if state is None:
        state = AppState()
        ng_app._aiqq_state = state  # type: ignore[attr-defined]
    return state


# ----------------------------------------------------------------------
# 控件小工具
# ----------------------------------------------------------------------
def field(label: str, width: str = 'w-56', **kw) -> ui.input:
    return ui.input(label, **kw).props('outlined dense').classes(width)


def textarea(label: str, rows: int = 4, **kw) -> ui.textarea:
    return ui.textarea(label, **kw).props('outlined dense').classes(
        'w-full').style('font-family:Consolas,monospace')


def switch(label: str) -> ui.switch:
    return ui.switch(label)


def card(title: str) -> ui.card:
    c = ui.card().classes('w-full')
    with c:
        ui.label(title).classes('text-cyan-3 text-base font-semibold')
    return c


# ----------------------------------------------------------------------
# 页面基类
# ----------------------------------------------------------------------
class PageView:
    """每个页面的基类。``build`` 负责画控件，``gather`` 把值写回配置。"""

    title = ''

    def __init__(self, state: AppState) -> None:
        self.state = state
        self.ctl = state.ctl
        self.w: Dict[str, Any] = {}       # 字段名 -> 控件
        self._built = False

    # -- 供子类实现 --
    def build(self) -> None:
        raise NotImplementedError

    def gather(self) -> None:
        """把控件值写回配置。

        默认实现：把所有登记的 ``self.w`` 字段按 ``config_forms`` 写回，
        覆盖「整页都是普通字段」的常见情况（互动页、杂项页）。
        有特殊映射（下拉框 ↔ 枚举）的页面请覆写。
        """
        if self.w:
            cf.apply_form(self.ctl.config, self.collect())

    # -- 公共 --
    def on_show(self) -> None:
        """切到本页时调用（默认无操作）。"""
        return

    def input_field(self, key: str, label: str, **kw) -> ui.input:
        w = field(label, **kw)
        self.w[key] = w
        return w

    def switch_field(self, key: str, label: str) -> ui.switch:
        w = switch(label)
        self.w[key] = w
        return w

    def textarea_field(self, key: str, label: str, rows: int = 4) -> ui.textarea:
        w = textarea(label, rows)
        self.w[key] = w
        return w

    def load(self) -> None:
        """把配置灌进控件。"""
        form = cf.read_form(self.ctl.config)
        for key, widget in self.w.items():
            val = form.get(key)
            if isinstance(widget, ui.switch):
                widget.value = bool(val)
            else:
                widget.value = '' if val is None else str(val)

    def collect(self) -> Dict[str, Any]:
        return {k: w.value for k, w in self.w.items()}


# ----------------------------------------------------------------------
# 连接页
# ----------------------------------------------------------------------
class ConnectPage(PageView):
    title = '连接'

    def build(self) -> None:
        cfg = self.ctl.config
        self._editing_fw = cfg.framework
        self.sel_fw = ui.select(['SnowLuma', 'NapCat'], label='启动框架',
                                value='NapCat' if cfg.framework == 'napcat' else 'SnowLuma',
                                on_change=lambda e: self._on_fw_change()) \
            .props('outlined dense').classes('w-40')
        self.input_field('launcherPath', '启动路径（留空=自动发现）').classes('flex-1')
        self.sel_mode = ui.select(['forward', 'reverse'], label='连接模式', value='forward') \
            .props('outlined dense').classes('w-44')
        self.input_field('url', '正向地址')
        self.input_field('accessToken', 'Access Token', password=True)
        self.input_field('listenHost', '反向监听地址')
        self.input_field('listenPort', '端口')
        self.groups = field('群白名单（逗号分隔，留空=全部群）', 'w-full')
        self.ignore = field('忽略群', 'w-full')
        self.sw_reconnect = switch('自动重连')
        self.input_field('health', '在线检测秒')
        self.status_lbl = ui.label('未连接').classes('text-grey-5')

        with card('OneBot 11 网关'):
            with ui.row().classes('w-full items-center gap-3'):
                self.sel_fw
                self.w['launcherPath']
            with ui.row().classes('w-full items-center gap-3'):
                self.sel_mode
                self.w['url']
            with ui.row().classes('w-full items-center gap-3'):
                self.w['accessToken']
                self.w['listenHost']
                self.w['listenPort']
            self.groups
            self.ignore
            with ui.row().classes('items-center gap-6'):
                self.sw_reconnect
                self.w['health']
            ui.label('SnowLuma/NapCat 会自动发现正在运行的目录并验证 token；'
                     '留空启动路径也能连接，只要它们已在运行。') \
                .classes('text-xs text-grey-5')
        with ui.row().classes('gap-3 mt-2'):
            ui.button('启动框架', on_click=self._launch).props('outline')
            ui.button('连接', on_click=self._connect).props('color=cyan')
            ui.button('重连', on_click=self._reconnect).props('outline')
            ui.button('断开', on_click=self._disconnect).props('outline')
        self.load()

    # -- 框架切换 --
    def _fw_key(self) -> str:
        return 'napcat' if str(self.sel_fw.value).lower().startswith('nap') else 'snowluma'

    def _on_fw_change(self) -> None:
        new = self._fw_key()
        if getattr(self, '_editing_fw', None) == new:
            return
        self._store_endpoint(getattr(self, '_editing_fw', 'snowluma'))
        self._editing_fw = new
        form = cf.read_endpoint(self.ctl.config, new)
        self.sel_mode.value = form['mode']
        self.w['url'].value = form['url']
        self.w['accessToken'].value = form['accessToken']
        self.w['listenHost'].value = form['listenHost']
        self.w['listenPort'].value = str(form['listenPort'])
        self.w['launcherPath'].value = form['launcherPath']

    def _store_endpoint(self, fw: str) -> None:
        cf.apply_endpoint(self.ctl.config, fw, {
            'mode': self.sel_mode.value, 'url': self.w['url'].value,
            'accessToken': self.w['accessToken'].value,
            'listenHost': self.w['listenHost'].value,
            'listenPort': self.w['listenPort'].value,
            'launcherPath': self.w['launcherPath'].value,
        })

    def load(self) -> None:
        cfg = self.ctl.config
        self._editing_fw = cfg.framework
        self.sel_fw.value = 'NapCat' if cfg.framework == 'napcat' else 'SnowLuma'
        form = cf.read_endpoint(cfg, cfg.framework)
        self.sel_mode.value = form['mode']
        self.w['url'].value = form['url']
        self.w['accessToken'].value = form['accessToken']
        self.w['listenHost'].value = form['listenHost']
        self.w['listenPort'].value = str(form['listenPort'])
        self.w['launcherPath'].value = form['launcherPath']
        self.groups.value = ', '.join(cfg.groups or [])
        self.ignore.value = ', '.join(cfg.ignoreGroups or [])
        self.sw_reconnect.value = bool(cfg.autoReconnect)
        self.w['health'].value = str(cfg.healthCheckSeconds)

    def gather(self) -> None:
        cfg = self.ctl.config
        fw = self._fw_key()
        cfg.framework = fw
        self._store_endpoint(fw)
        cfg.groups = cf.split_list(self.groups.value)
        cfg.ignoreGroups = cf.split_list(self.ignore.value)
        cfg.autoReconnect = bool(self.sw_reconnect.value)
        try:
            cfg.healthCheckSeconds = int(self.w['health'].value)
        except (TypeError, ValueError):
            cfg.healthCheckSeconds = 30

    # -- 按钮 --
    def _launch(self) -> None:
        self.gather()
        self.ctl.launch_framework()
        ui.notify('已尝试启动框架')

    def _connect(self) -> None:
        self.gather()
        self.ctl.start_qq()
        ui.notify('正在连接 QQ 网关…')

    def _reconnect(self) -> None:
        self.gather()
        self.ctl.restart_qq()
        ui.notify('正在重连…')

    def _disconnect(self) -> None:
        self.ctl.stop_qq()
        ui.notify('已断开')

    def set_status(self, text: str, color: str = 'text-grey-5') -> None:
        self.status_lbl.text = text
        self.status_lbl.classes(replace=color)


# ----------------------------------------------------------------------
# AI 配置页
# ----------------------------------------------------------------------
class AiPage(PageView):
    title = 'AI 配置'

    def build(self) -> None:
        self.sel_provider = ui.select(PROVIDERS, label='提供方', value='openai',
                                      on_change=lambda e: self._on_provider()) \
            .props('outlined dense').classes('w-44')
        self.input_field('ai.model', '模型')
        self.input_field('ai.baseUrl', 'API 地址').classes('w-full')
        self.input_field('ai.apiKey', 'API 密钥', password=True).classes('w-full')
        self.input_field('ai.temperature', '温度')
        self.input_field('ai.maxTokens', '最大 tokens')
        self.input_field('ai.timeoutSeconds', '超时秒')
        self.input_field('ai.retryCount', '重试次数')

        with card('大模型（OpenAI 兼容 / Anthropic）'):
            with ui.row().classes('w-full items-center gap-3'):
                self.sel_provider
                self.w['ai.model']
            self.w['ai.baseUrl']
            self.w['ai.apiKey']
            with ui.row().classes('items-center gap-3'):
                for k in ('ai.temperature', 'ai.maxTokens',
                          'ai.timeoutSeconds', 'ai.retryCount'):
                    self.w[k].classes('w-32')

        self.textarea_field('ai.systemPrompt', '人设提示词', rows=5).classes('w-full')
        with card('人设 / 提示词'):
            self.w['ai.systemPrompt']

        self.switch_field('ai.mentionReply', '被 @ 时回复')
        self.switch_field('ai.triggerEnabled', '触发词回复')
        self.switch_field('ai.autoReply', '每条都回复')
        self.input_field('ai.autoReplyChance', '概率 %').classes('w-32')
        self.input_field('ai.triggerWord', '触发词（必须开头，逗号分隔多个）').classes('w-full')
        self.input_field('ai.triggerRegex', '触发正则（可选，高级）').classes('w-full')
        self.switch_field('ai.atReply', '回复时 @ 对方')
        self.switch_field('ai.quoteReply', '引用触发消息')
        self.input_field('ai.cooldownSeconds', '冷却秒').classes('w-32')
        self.switch_field('ai.privateReplyEnabled', '私聊也回复')
        self.switch_field('ai.privateAlwaysReply', '私聊每条都回')
        with card('回复规则'):
            with ui.row().classes('items-center gap-6'):
                self.w['ai.mentionReply']
                self.w['ai.triggerEnabled']
                self.w['ai.autoReply']
                self.w['ai.autoReplyChance']
            self.w['ai.triggerWord']
            self.w['ai.triggerRegex']
            with ui.row().classes('items-center gap-6'):
                self.w['ai.atReply']
                self.w['ai.quoteReply']
                self.w['ai.cooldownSeconds']
            with ui.row().classes('items-center gap-6'):
                self.w['ai.privateReplyEnabled']
                self.w['ai.privateAlwaysReply']

        self.switch_field('ai.contextEnabled', '启用上下文')
        self.input_field('ai.contextLength', '上下文长度')
        self.input_field('ai.contextTokenBudget', 'Token 预算')
        self.input_field('ai.maxReplyMessages', '最大回复条数')
        self.input_field('ai.maxCharsPerMessage', '单条最大字数')
        with card('上下文与限制'):
            with ui.row().classes('items-center gap-6'):
                self.w['ai.contextEnabled']
                self.w['ai.contextLength']
                self.w['ai.contextTokenBudget']
            with ui.row().classes('items-center gap-6'):
                self.w['ai.maxReplyMessages']
                self.w['ai.maxCharsPerMessage']

        self.sel_search_provider = ui.select(
            SEARCH_PROVIDER_LABELS, label='搜索来源',
            value=SEARCH_PROVIDER_LABELS[0]).props('outlined dense').classes('w-60')
        self.sel_search_mode = ui.select(
            SEARCH_MODE_LABELS, label='什么时候搜',
            value=SEARCH_MODE_LABELS[0]).props('outlined dense').classes('w-60')
        self.switch_field('ai.searchEnabled', '启用联网搜索')
        self.input_field('ai.searchMaxResults', '结果条数')
        self.input_field('ai.searchTimeoutSeconds', '超时秒')
        self.input_field('ai.searchKeywords', '自动搜索关键词（逗号分隔）').classes('w-full')
        self.input_field('ai.searchApiUrl', '自定义接口地址（带 {query} 走 GET）').classes('w-full')
        self.input_field('ai.searchApiKey', '自定义接口 Key', password=True).classes('w-full')
        with card('联网搜索'):
            self.w['ai.searchEnabled']
            with ui.row().classes('items-center gap-3'):
                self.sel_search_provider
                self.sel_search_mode
            with ui.row().classes('items-center gap-3'):
                self.w['ai.searchMaxResults']
                self.w['ai.searchTimeoutSeconds']
            self.w['ai.searchKeywords']
            self.w['ai.searchApiUrl']
            self.w['ai.searchApiKey']

        self.switch_field('ai.stripTrigger', '回复中移除触发词（防注入自触发）')
        self.textarea_field('ai.blockedWords', '违禁词（每行一个，含则整条丢弃）', rows=4)
        self.textarea_field('ai.blacklist', '黑名单（每行一个 QQ 号）', rows=3)
        with card('输出过滤'):
            self.w['ai.stripTrigger']
            self.w['ai.blockedWords']
            self.w['ai.blacklist']
        self.load()

    def _on_provider(self) -> None:
        prov = self.sel_provider.value or 'openai'
        base = self.w['ai.baseUrl']
        if prov in DEFAULT_BASE_URLS and not (base.value or '').strip():
            base.value = DEFAULT_BASE_URLS[prov]

    def load(self) -> None:
        cfg = self.ctl.config
        super().load()
        self.sel_provider.value = cfg.ai.provider or 'openai'
        self.sel_search_provider.value = dict(
            zip(SEARCH_PROVIDER_KEYS, SEARCH_PROVIDER_LABELS)).get(
                cfg.ai.searchProvider, SEARCH_PROVIDER_LABELS[0])
        self.sel_search_mode.value = dict(
            zip(SEARCH_MODE_KEYS, SEARCH_MODE_LABELS)).get(
                cfg.ai.searchMode, SEARCH_MODE_LABELS[0])

    def gather(self) -> None:
        form = self.collect()
        form['ai.provider'] = self.sel_provider.value or 'openai'
        form['ai.searchProvider'] = dict(
            zip(SEARCH_PROVIDER_LABELS, SEARCH_PROVIDER_KEYS)).get(
                self.sel_search_provider.value or '',
                self.ctl.config.ai.searchProvider)
        form['ai.searchMode'] = dict(
            zip(SEARCH_MODE_LABELS, SEARCH_MODE_KEYS)).get(
                self.sel_search_mode.value or '', self.ctl.config.ai.searchMode)
        cf.apply_form(self.ctl.config, form)


# ----------------------------------------------------------------------
# 互动页
# ----------------------------------------------------------------------
class InteractPage(PageView):
    title = '互动'

    def build(self) -> None:
        self.switch_field('song.enabled', '启用点歌')
        self.input_field('song.trigger', '触发词（必须开头）')
        self.input_field('song.platform', '平台 auto/qq/163')
        self.input_field('song.cooldownSeconds', '冷却秒')
        self.input_field('song.timeoutSeconds', '超时秒')
        self.input_field('song.neteaseCookie', '网易云会员 Cookie（含 MUSIC_U）',
                         password=True).classes('w-full')
        with card('点歌'):
            self.w['song.enabled']
            with ui.row().classes('items-center gap-3'):
                for k in ('song.trigger', 'song.platform',
                          'song.cooldownSeconds', 'song.timeoutSeconds'):
                    self.w[k]
            self.w['song.neteaseCookie']
            ui.label('登录网易云会员后 VIP 歌也能解析出完整可播放直链。') \
                .classes('text-xs text-grey-5')

        self.switch_field('affinity.enabled', '启用好感度')
        self.input_field('affinity.queryTrigger', '查询触发词')
        self.input_field('affinity.start', '初始')
        self.input_field('affinity.maximum', '上限')
        self.input_field('affinity.gainPerChat', '每次被搭话+')
        self.input_field('affinity.dailyCap', '每天上限')
        self.switch_field('affinity.promptHint', '影响人设提示词')
        self.switch_field('affinity.persist', '保存到 affinity.json')
        self.switch_field('affinity.checkinEnabled', '启用每日签到')
        self.input_field('affinity.checkinTrigger', '签到触发词')
        self.input_field('affinity.checkinGain', '签到加')
        with card('好感度 / 每日签到'):
            self.w['affinity.enabled']
            with ui.row().classes('items-center gap-3'):
                for k in ('affinity.queryTrigger', 'affinity.start', 'affinity.maximum',
                          'affinity.gainPerChat', 'affinity.dailyCap'):
                    self.w[k]
            with ui.row().classes('items-center gap-6'):
                self.w['affinity.promptHint']
                self.w['affinity.persist']
            with ui.row().classes('items-center gap-3'):
                self.w['affinity.checkinEnabled']
                self.w['affinity.checkinTrigger']
                self.w['affinity.checkinGain']

        self.switch_field('poke.enabled', '启用拍一拍')
        self.switch_field('poke.pokeBack', '被拍就拍回去')
        self.input_field('poke.pokeBackChance', '回拍概率%')
        self.switch_field('poke.proactive', '好感度高时主动拍')
        self.input_field('poke.affinityThreshold', '好感度≥')
        self.input_field('poke.proactiveChance', '概率%')
        self.input_field('poke.cooldownSeconds', '同群冷却秒')
        with card('拍一拍'):
            self.w['poke.enabled']
            with ui.row().classes('items-center gap-6'):
                self.w['poke.pokeBack']
                self.w['poke.pokeBackChance']
            with ui.row().classes('items-center gap-6'):
                self.w['poke.proactive']
                self.w['poke.affinityThreshold']
                self.w['poke.proactiveChance']
                self.w['poke.cooldownSeconds']

        self.switch_field('requests.enabled', '启用自动同意')
        self.switch_field('requests.friend', '好友申请')
        self.switch_field('requests.groupInvite', '邀请入群')
        self.switch_field('requests.groupJoin', '加群申请')
        self.switch_field('requests.respectGroupFilter', '「邀请入群」也遵守群白名单')
        with card('自动同意'):
            self.w['requests.enabled']
            with ui.row().classes('items-center gap-6'):
                self.w['requests.friend']
                self.w['requests.groupInvite']
                self.w['requests.groupJoin']
            self.w['requests.respectGroupFilter']
        self.load()


# ----------------------------------------------------------------------
# 杂项页
# ----------------------------------------------------------------------
class MiscPage(PageView):
    title = '杂项'

    def build(self) -> None:
        self.sel_source = ui.select(VIDEO_SOURCE_LABELS, label='推荐来源',
                                    value=VIDEO_SOURCE_LABELS[0]) \
            .props('outlined dense').classes('w-56')
        self.switch_field('misc.videoEnabled', '启用视频推荐')
        self.input_field('misc.videoTrigger', '触发词')
        self.input_field('misc.videoCount', '每次推几条')
        self.input_field('misc.videoCooldownSeconds', '全服冷却秒')
        self.input_field('misc.videoTitle', '抬头文案').classes('w-full')
        self.input_field('misc.videoItemText', '每条文案').classes('w-full')
        self.input_field('misc.videoCoolText', '冷却中提示').classes('w-full')
        self.input_field('misc.videoFailText', '失败提示').classes('w-full')
        self.input_field('misc.biliCookie', 'B 站 Cookie（整条或 SESSDATA）',
                         password=True).classes('w-full')
        with card('视频推荐'):
            self.w['misc.videoEnabled']
            with ui.row().classes('items-center gap-3'):
                self.w['misc.videoTrigger']
                self.sel_source
            with ui.row().classes('items-center gap-3'):
                self.w['misc.videoCount']
                self.w['misc.videoCooldownSeconds']
            self.w['misc.videoTitle']
            self.w['misc.videoItemText']
            self.w['misc.videoCoolText']
            self.w['misc.videoFailText']
            ui.label('占位符：{player} {count} {source} {index} {title} {owner} {link} {wait}') \
                .classes('text-xs text-grey-5')
        with card('B 站账号'):
            self.w['misc.biliCookie']
            ui.label('只有来源选「我的收藏夹」才需要。') \
                .classes('text-xs text-grey-5')
        self.load()

    def load(self) -> None:
        cfg = self.ctl.config
        super().load()
        self.sel_source.value = dict(zip(VIDEO_SOURCE_KEYS, VIDEO_SOURCE_LABELS)).get(
            cfg.misc.videoSource, VIDEO_SOURCE_LABELS[0])

    def gather(self) -> None:
        form = self.collect()
        form['misc.videoSource'] = dict(
            zip(VIDEO_SOURCE_LABELS, VIDEO_SOURCE_KEYS)).get(
                self.sel_source.value or '', self.ctl.config.misc.videoSource)
        cf.apply_form(self.ctl.config, form)


# ----------------------------------------------------------------------
# 玩法页（签到 / 积分 / 商店 / 任务 / 小游戏）
# ----------------------------------------------------------------------
class PlayPage(PageView):
    title = '玩法'

    _TRIGGERS = (
        ('signTrigger', '签到'), ('pointsTrigger', '积分'), ('profileTrigger', '我的'),
        ('shopTrigger', '商店'), ('buyTrigger', '购买'), ('makeupTrigger', '补签'),
        ('doubleTrigger', '翻倍卡'), ('fortuneTrigger', '运势'), ('rankTrigger', '排行榜'),
        ('taskTrigger', '任务'), ('claimTrigger', '领取'), ('rpsTrigger', '猜拳'),
        ('diceTrigger', '骰子'), ('redpacketTrigger', '红包'), ('grabTrigger', '抢红包'),
        ('quizTrigger', '答题'), ('answerTrigger', '答案'), ('lotteryTrigger', '抽奖'),
        ('titleTrigger', '称号'), ('helpTrigger', '玩法帮助'),
        ('helpAlias', '帮助（别名）'),
    )

    def build(self) -> None:
        self.switch_field('play.enabled', '启用玩法中心')

        for k, label in (
            ('play.signBase', '签到基础积分'),
            ('play.signStreakBonus', '连签每日额外+'),
            ('play.signStreakBonusCap', '连签加成上限'),
            ('play.chatPoints', '每条群消息+'),
            ('play.chatPointsDailyCap', '聊天积分每日上限'),
            ('play.fortuneBonusMin', '运势积分下限'),
            ('play.fortuneBonusMax', '运势积分上限'),
        ):
            self.input_field(k, label)
        with card('签到与积分'):
            self.w['play.enabled']
            for row in (
                ('play.signBase', 'play.signStreakBonus', 'play.signStreakBonusCap'),
                ('play.chatPoints', 'play.chatPointsDailyCap'),
                ('play.fortuneBonusMin', 'play.fortuneBonusMax'),
            ):
                with ui.row().classes('items-center gap-3'):
                    for k in row:
                        self.w[k]
            ui.label('签到按连签天数递增加成（受上限约束）；聊天积分每人每天有上限；'
                     '每日运势首次查询会附带一小笔随机积分。') \
                .classes('text-xs text-grey-5')

        for k, label in (
            ('play.taskChatTarget', '群聊任务目标条数'),
            ('play.taskChatReward', '群聊任务奖励'),
            ('play.taskSignReward', '签到任务奖励'),
            ('play.taskPlayReward', '玩法任务奖励'),
        ):
            self.input_field(k, label)
        with card('每日任务'):
            with ui.row().classes('items-center gap-3'):
                for k in ('play.taskChatTarget', 'play.taskChatReward',
                          'play.taskSignReward', 'play.taskPlayReward'):
                    self.w[k]
            ui.label('每天 0 点重置：签到、群聊 N 条、使用任意玩法命令各给一份积分奖励。') \
                .classes('text-xs text-grey-5')

        for k, label in (
            ('play.makeupPrice', '补签卡价格'),
            ('play.doublePrice', '翻倍卡价格'),
            ('play.doubleMultiplier', '翻倍倍数'),
            ('play.titlePrice', '称号价格'),
        ):
            self.input_field(k, label)
        self.input_field('play.titles', '商店称号（逗号分隔）').classes('w-full')
        with card('积分商店与卡券'):
            with ui.row().classes('items-center gap-3'):
                for k in ('play.makeupPrice', 'play.doublePrice',
                          'play.doubleMultiplier', 'play.titlePrice'):
                    self.w[k]
            self.w['play.titles']
            ui.label('补签卡：补回昨天漏签、连签不断；翻倍卡：下一次签到积分 ×倍数；'
                     '称号：购买后用 /称号 名称 装备。') \
                .classes('text-xs text-grey-5')

        for k, label in (
            ('play.rpsStake', '猜拳押注积分'),
            ('play.diceReward', '骰子6点奖励'),
            ('play.redpacketMin', '红包最低总积分'),
            ('play.redpacketMaxCount', '红包最大个数'),
            ('play.redpacketExpireSeconds', '红包有效期秒'),
            ('play.quizReward', '答题奖励'),
            ('play.quizTimeoutSeconds', '答题时限秒'),
            ('play.lotteryMin', '抽奖保底'),
            ('play.lotteryMax', '抽奖上限'),
            ('play.lotteryJackpot', '抽奖大奖'),
        ):
            self.input_field(k, label)
        with card('小游戏与红包'):
            for row in (
                ('play.rpsStake', 'play.diceReward'),
                ('play.redpacketMin', 'play.redpacketMaxCount', 'play.redpacketExpireSeconds'),
                ('play.quizReward', 'play.quizTimeoutSeconds'),
                ('play.lotteryMin', 'play.lotteryMax', 'play.lotteryJackpot'),
            ):
                with ui.row().classes('items-center gap-3'):
                    for k in row:
                        self.w[k]
            ui.label('猜拳押注输赢同额（平局不变）；骰子掷出 6 得奖励；红包先扣发红包者的积分；'
                     '答题/抽奖每人每天限制一次或一道。') \
                .classes('text-xs text-grey-5')

        for name, label in self._TRIGGERS:
            self.input_field('play.%s' % name, label, ).classes('w-36')
        with card('触发词（消息必须以它开头）'):
            for i in range(0, len(self._TRIGGERS), 5):
                with ui.row().classes('items-center gap-2 flex-wrap'):
                    for name, _label in self._TRIGGERS[i:i + 5]:
                        self.w['play.%s' % name].classes('w-36')
            ui.label('例如：/签到、/猜拳 石头、/红包 100 5。触发词可自由改，改完记得保存设置。') \
                .classes('text-xs text-grey-5')
        self.load()


# ----------------------------------------------------------------------
# 群 / 私聊 覆盖配置页
# ----------------------------------------------------------------------
#: 每个分组里要展示的字段（字段名 -> 中文标签）
SECTION_FIELDS: Dict[str, List[tuple]] = {
    'ai': [('provider', '提供方'), ('baseUrl', 'API 地址'), ('apiKey', 'API 密钥'),
           ('model', '模型'), ('temperature', '温度'), ('maxTokens', 'max tokens'),
           ('systemPrompt', '人设提示词'), ('triggerWord', '触发词'),
           ('triggerRegex', '触发正则'), ('mentionReply', '被@回复'),
           ('autoReply', '每条都回'), ('autoReplyChance', '概率%'),
           ('atReply', '回复时@'), ('quoteReply', '引用'),
           ('cooldownSeconds', '冷却秒'), ('contextEnabled', '启用上下文'),
           ('contextLength', '上下文长度'), ('contextTokenBudget', 'Token 预算'),
           ('maxReplyMessages', '最大条数'), ('maxCharsPerMessage', '单条字数'),
           ('privateReplyEnabled', '私聊也回复'),
           ('privateAlwaysReply', '私聊每条都回'),
           ('searchEnabled', '启用搜索'), ('searchKeywords', '搜索关键词'),
           ('searchProvider', '搜索来源'), ('searchMode', '搜索时机'),
           ('searchMaxResults', '结果条数'), ('stripTrigger', '移除触发词')],
    'song': [('enabled', '启用点歌'), ('trigger', '触发词'),
             ('platform', '平台'), ('cooldownSeconds', '冷却秒')],
    'affinity': [('enabled', '启用好感度'), ('queryTrigger', '查询触发词'),
                 ('start', '初始'), ('maximum', '上限'),
                 ('gainPerChat', '每次+'), ('dailyCap', '每天上限'),
                 ('promptHint', '影响提示词'), ('checkinEnabled', '启用签到'),
                 ('checkinTrigger', '签到触发词'), ('checkinGain', '签到+')],
    'poke': [('enabled', '启用拍一拍'), ('pokeBack', '被拍回拍'),
             ('pokeBackChance', '回拍概率%'), ('proactive', '主动拍'),
             ('affinityThreshold', '好感度≥'), ('proactiveChance', '概率%'),
             ('cooldownSeconds', '冷却秒')],
    'requests': [('enabled', '启用自动同意'), ('friend', '好友申请'),
                 ('groupInvite', '邀请入群'), ('groupJoin', '加群申请'),
                 ('respectGroupFilter', '遵守群白名单')],
    'misc': [('videoEnabled', '启用视频推荐'), ('videoTrigger', '触发词'),
             ('videoSource', '来源'), ('videoCount', '推几条'),
             ('videoCooldownSeconds', '冷却秒')],
}

#: 私聊作用域下隐藏的分组（需要群号，语义不成立）
PRIVATE_HIDDEN = ('requests', 'song', 'misc')


def _is_bool_field(section: str, fname: str) -> bool:
    """该字段在 dataclass 里是不是 bool。

    不能靠字段名前缀猜：``searchKeywords`` 以 ``search`` 开头但它是字符串，
    猜错会把用户的关键词写成 ``"True"``。这里直接看真实默认值的类型。
    """
    from .config import (AffinityConfig, AiConfig, MiscConfig, PokeConfig,
                         RequestConfig, SongConfig)
    cls = {'ai': AiConfig, 'song': SongConfig, 'affinity': AffinityConfig,
           'poke': PokeConfig, 'requests': RequestConfig, 'misc': MiscConfig}[section]
    default = getattr(cls, fname, None)
    return isinstance(default, bool)


class ScopePage(PageView):
    title = '群/私聊'

    def build(self) -> None:
        self.store = self.state.scopes
        self._kind = GROUP
        self._sid: Optional[str] = None
        self._sw: Dict[str, ui.switch] = {}
        self._sect_w: Dict[str, Dict[str, Any]] = {}

        # ---- 左栏 ----
        self.sel_kind = ui.select(['群聊', '私聊'], label='类型', value='群聊',
                                  on_change=lambda e: self._switch_kind()) \
            .props('outlined dense').classes('w-full')
        self.scope_list = ui.column().classes('w-full gap-1')
        self.t_new = field('群号 / QQ 号', 'w-full')
        with ui.card().classes('w-72 shrink-0'):
            ui.label('作用域').classes('text-cyan-3 font-semibold')
            self.sel_kind
            with ui.scroll_area().classes('w-full').style('max-height:52vh'):
                self.scope_list
            with ui.row().classes('items-center gap-2 w-full'):
                self.t_new
                ui.button(icon='add', on_click=lambda e: self._add_scope()) \
                    .props('flat dense')
            with ui.row().classes('gap-2'):
                ui.button('刷新群列表', on_click=lambda e: self._refresh_list()) \
                    .props('outline dense')
                ui.button('重载文件', on_click=lambda e: self._reload_file()) \
                    .props('outline dense')

        # ---- 右栏 ----
        self.title_lbl = ui.label('请选择左侧某个群 / 私聊') \
            .classes('text-lg font-semibold')
        self.body = ui.column().classes('w-full gap-2')
        self.footer = ui.label('').classes('text-xs text-grey-5')

        with ui.row().classes('w-full gap-4 no-wrap items-start'):
            ui.card().classes('w-72 shrink-0')
            with ui.column().classes('flex-1 gap-2'):
                self.title_lbl
                ui.label('勾选分组前的「覆盖全局」= 该分组覆盖全局；不勾选则完全继承「AI 配置」页的默认值。') \
                    .classes('text-xs text-grey-5')
                self.body
                self.footer

        self._build_sections()
        self._refresh_list()

    # -- 右侧分组 --
    def _build_sections(self) -> None:
        """每个分组一张卡片：「覆盖全局」开关 + 按类型排布的控件。

        控件**在创建时就放进最终容器**（布尔一行 4 个 / 文本一行 3 个 / 文本框独占一行），
        不做事后 move() 重组——那样既脆又难排查。
        """
        for section in SECTIONS:
            widgets: Dict[str, Any] = {}
            specs = SECTION_FIELDS.get(section, [])
            with ui.card().classes('w-full'):
                sw = ui.switch('覆盖全局', value=False,
                               on_change=lambda e, s=section: self._toggle(s))
                self._sw[section] = sw

                # 1) 布尔项：一行 4 个
                bool_specs = [(f, l) for f, l in specs
                              if _is_bool_field(section, f)]
                for i in range(0, len(bool_specs), 4):
                    with ui.row().classes('items-center gap-4 flex-wrap'):
                        for fname, label in bool_specs[i:i + 4]:
                            w = ui.switch(label)
                            w.disable()
                            widgets[fname] = w

                # 2) 长文本框：独占一行
                if any(f == 'systemPrompt' for f, _ in specs):
                    w = ui.textarea('人设提示词').props('outlined dense') \
                        .classes('w-full').style('font-family:Consolas,monospace')
                    w.disable()
                    widgets['systemPrompt'] = w

                # 3) 其余文本项：一行 3 个
                text_specs = [(f, l) for f, l in specs
                              if not _is_bool_field(section, f)
                              and f != 'systemPrompt']
                for i in range(0, len(text_specs), 3):
                    with ui.row().classes('items-center gap-3 flex-wrap'):
                        for fname, label in text_specs[i:i + 3]:
                            w = ui.input(label).props('outlined dense') \
                                .classes('w-44')
                            w.disable()
                            widgets[fname] = w
            self._sect_w[section] = widgets

    # -- 左侧列表 --
    def _switch_kind(self) -> None:
        self._kind = GROUP if self.sel_kind.value == '群聊' else PRIVATE
        self._sid = None
        self._refresh_list()
        self._render(None)

    def _refresh_list(self) -> None:
        self.scope_list.clear()
        ids: List[Any] = []
        if self._kind == GROUP:
            try:
                for gid, gname in sorted(self.ctl._group_names.items()):
                    ids.append((gid, gname))
            except Exception:  # noqa: BLE001
                pass
        for _kind, sid, name in self.store.list_scopes(self._kind):
            if not any(x[0] == sid for x in ids):
                ids.append((sid, name))
        with self.scope_list:
            for sid, name in ids:
                has = self.store.has_scope(self._kind, sid)
                with ui.row().classes('w-full items-center gap-1 cursor-pointer '
                                      'hover:bg-grey-9 rounded px-1'):
                    ui.icon('tune' if has else 'radio_button_unchecked') \
                        .classes('text-cyan-3' if has else 'text-grey-5')
                    with ui.column().classes('gap-0'):
                        ui.label(name or sid).classes('text-sm')
                        ui.label(sid).classes('text-xs text-grey-5')
                    ui.space()
                    ui.button(icon='edit', on_click=lambda e, s=sid, n=name:
                              self._select(s, n)).props('flat dense')

    def _select(self, sid: str, name: str = '') -> None:
        self._sid = sid
        if name:
            self.store.set_name(self._kind, sid, name)
        self._render(sid)

    def _add_scope(self) -> None:
        sid = (self.t_new.value or '').strip()
        if not sid.isdigit():
            ui.notify('请填数字群号 / QQ 号', type='negative')
            return
        self._select(sid)
        self.t_new.value = ''

    def _reload_file(self) -> None:
        self.store.load()
        self._refresh_list()
        self._render(self._sid)
        ui.notify('scopes.json 已重载')

    # -- 渲染 --
    def _base_map(self) -> Dict[str, Any]:
        c = self.ctl.config
        return {'ai': c.ai, 'song': c.song, 'affinity': c.affinity,
                'poke': c.poke, 'requests': c.requests, 'misc': c.misc}

    def _render(self, sid: Optional[str]) -> None:
        if sid is None:
            self.title_lbl.text = '请选择左侧某个群 / 私聊'
        else:
            kind_label = '群' if self._kind == GROUP else '私聊'
            name = self.store.name_of(self._kind, sid)
            self.title_lbl.text = '编辑：%s %s%s' % (
                kind_label, sid, ('「%s」' % name) if name else '')
        base_map = self._base_map()
        for section in SECTIONS:
            hidden = self._kind == PRIVATE and section in PRIVATE_HIDDEN
            override = {} if sid is None or hidden else self.store.get_fields(
                self._kind, sid, section)
            on = bool(override) and not hidden
            self._sw[section].value = on
            self._apply_enabled(section, on)
            base = base_map[section]
            for fname, w in self._sect_w[section].items():
                val = override.get(fname, getattr(base, fname, ''))
                w.value = bool(val) if isinstance(w, ui.switch) else (
                    '' if val is None else str(val))
        n_g = len(self.store.list_scopes(GROUP))
        n_p = len(self.store.list_scopes(PRIVATE))
        self.footer.text = '%d 个群、%d 个私聊有自定义配置 · scopes.json %s' % (
            n_g, n_p, '已保存' if self.store.list_scopes() else '为空')

    def _apply_enabled(self, section: str, on: bool) -> None:
        for w in self._sect_w[section].values():
            if on:
                w.enable()
            else:
                w.disable()

    def _toggle(self, section: str) -> None:
        self._apply_enabled(section, bool(self._sw[section].value))

    # -- 保存 --
    def _collect(self, section: str) -> Dict[str, Any]:
        if not self._sw[section].value:
            return {}
        base = self._base_map()[section]
        out: Dict[str, Any] = {}
        for fname, w in self._sect_w[section].items():
            raw = w.value
            default = getattr(base, fname, None)
            if isinstance(default, bool):
                out[fname] = bool(raw)
            elif isinstance(default, int):
                try:
                    out[fname] = int(raw)
                except (TypeError, ValueError):
                    out[fname] = default
            elif isinstance(default, float):
                try:
                    out[fname] = float(raw)
                except (TypeError, ValueError):
                    out[fname] = default
            else:
                out[fname] = '' if raw is None else str(raw)
        return out

    def _save_scope(self) -> None:
        if not self._sid:
            ui.notify('先选一个作用域', type='warning')
            return
        for section in SECTIONS:
            if self._kind == PRIVATE and section in PRIVATE_HIDDEN:
                continue
            self.store.set_section(self._kind, self._sid, section,
                                   self._collect(section))
        self.store.save()
        self._render(self._sid)
        self._refresh_list()
        ui.notify('已保存作用域 %s' % self._sid, type='positive')

    def _reset_scope(self) -> None:
        if not self._sid:
            return
        self.store.delete_scope(self._kind, self._sid)
        self.store.save()
        self._render(self._sid)
        self._refresh_list()
        ui.notify('已恢复为全部继承全局')

    def gather(self) -> None:
        # 覆盖配置独立于 config.json，由按钮单独保存
        return

    def on_show(self) -> None:
        self._refresh_list()


# ----------------------------------------------------------------------
# 日志页
# ----------------------------------------------------------------------
class LogPage(PageView):
    title = '日志'

    def build(self) -> None:
        self.lines: List[str] = []
        self.log_box = ui.log(max_lines=3000).classes('w-full').style(
            'height:60vh; font-family:Consolas,monospace; font-size:12px')
        self.t_gid = field('群号', 'w-40')
        self.t_text = field('内容', 'flex-1')
        with ui.card().classes('w-full'):
            self.log_box
        with ui.row().classes('w-full items-center gap-2'):
            self.t_gid
            self.t_text
            ui.button('手动发送', on_click=self._manual_send).props('color=cyan')

    def _manual_send(self) -> None:
        gid = (self.t_gid.value or '').strip()
        text = (self.t_text.value or '').strip()
        if not gid or not text:
            return
        if self.ctl.send_manual(gid, text):
            ui.notify('已发送')
            self.t_text.value = ''
        else:
            ui.notify('发送失败：QQ 引擎未连接', type='negative')

    def append(self, line: str) -> None:
        try:
            self.log_box.push(line)
        except Exception:  # noqa: BLE001
            pass

    def gather(self) -> None:
        return


# ----------------------------------------------------------------------
# 主界面
# ----------------------------------------------------------------------
PAGE_DEFS = [
    ('连接', 'link', ConnectPage),
    ('AI 配置', 'smart_toy', AiPage),
    ('互动', 'celebration', InteractPage),
    ('玩法', 'emoji_events', PlayPage),
    ('杂项', 'extension', MiscPage),
    ('群/私聊', 'tune', ScopePage),
    ('日志', 'article', LogPage),
]


def build_ui() -> None:
    """构建整个界面（每个浏览器会话调用一次）。"""
    state = get_state()
    pages: Dict[str, PageView] = {}

    ui.page_title('AI QQ Friends')
    ui.dark_mode().enable()

    # ---- 顶栏 ----
    status = ui.label('未连接').classes('text-xs text-grey-5')
    sw_ai = ui.switch('AI 群友开关', value=bool(state.ctl.config.ai.enabled))

    def save_all() -> None:
        for p in pages.values():
            try:
                p.gather()
            except Exception as e:  # noqa: BLE001
                state.ctl.notify('界面读取出错: %s' % e, 'warn')
        state.save_all({})
        ui.notify('设置已保存', type='positive')

    def on_ai_toggle() -> None:
        for p in pages.values():
            try:
                p.gather()
            except Exception:  # noqa: BLE001
                pass
        state.ctl.set_ai_enabled(bool(sw_ai.value))

    def clear_ctx() -> None:
        state.ctl.clear_context()
        ui.notify('上下文已清空')

    with ui.header().classes('items-center gap-3 py-1'):
        ui.label('AI QQ Friends').classes('text-base font-bold text-cyan-3')
        ui.separator().props('vertical')
        ui.button('连接', on_click=lambda: pages['连接']._connect()).props('flat dense')
        ui.button('断开', on_click=lambda: pages['连接']._disconnect()).props('flat dense')
        sw_ai.on_value_change(on_ai_toggle)
        ui.button('重开上下文', on_click=clear_ctx).props('flat dense')
        ui.button('保存设置', on_click=save_all).props('color=cyan dense')
        ui.space()
        status

    # ---- 左导航 ----
    def show(name: str) -> None:
        holder.clear()
        page = pages.get(name)
        if page is None:
            return
        with holder:
            try:
                page.build()
            except Exception as e:  # noqa: BLE001
                ui.label('页面构建失败：%s' % e).classes('text-red-4')
        try:
            page.on_show()
        except Exception:  # noqa: BLE001
            pass

    with ui.left_drawer(value=True, bordered=True).classes('bg-grey-10 p-2'):
        ui.label('页面').classes('text-xs text-grey-5 px-2 pb-1')
        for name, icon, _cls in PAGE_DEFS:
            ui.button(name, icon=icon,
                      on_click=lambda e, n=name: show(n)) \
                .props('flat align=left no-caps').classes('w-full')

    # ---- 内容区 ----
    with ui.column().classes('w-full p-3 gap-3'):
        holder = ui.column().classes('w-full gap-3')

    # 先把所有页面对象建出来（顶栏按钮 / gather 要用），再渲染当前页
    for name, _icon, cls in PAGE_DEFS:
        pages[name] = cls(state)

    show('连接')

    # ---- 事件泵 ----
    def pump() -> None:
        connect_page = pages.get('连接')
        for ev in state.ctl.drain_ui():
            kind = ev.get('kind')
            if kind == 'log':
                lp = pages.get('日志')
                if lp is not None and getattr(lp, 'log_box', None) is not None:
                    lp.append(ev.get('line') or '')
            elif kind == 'status':
                st = ev.get('state')
                if st == 'connected':
                    sid = ev.get('selfId') or ''
                    state.ctl.set_self_id(sid)
                    status.text = '已连接 %s' % sid
                    status.classes(replace='text-xs text-green-4')
                    if connect_page is not None:
                        connect_page.set_status('QQ 已连接 %s' % sid, 'text-green-4')
                elif st == 'connecting':
                    status.text = '连接中…'
                    status.classes(replace='text-xs text-orange-4')
                    if connect_page is not None:
                        connect_page.set_status('QQ 连接中…', 'text-orange-4')
                else:
                    status.text = '未连接'
                    status.classes(replace='text-xs text-grey-5')
                    if connect_page is not None:
                        connect_page.set_status('QQ 未连接')
            elif kind == 'restricted':
                status.text = 'QQ 受限/离线'
                status.classes(replace='text-xs text-red-4')
                if connect_page is not None:
                    connect_page.set_status('QQ 受限/离线', 'text-red-4')
        try:
            state.ctl.log_saver.maybe_roll()
        except Exception:  # noqa: BLE001
            pass

    ui.timer(0.2, pump)


# ----------------------------------------------------------------------
# 入口
# ----------------------------------------------------------------------
@ui.page('/')
def build_ui_page() -> None:
    """浏览器访问根路径时构建界面。

    ``@ui.page`` 在**模块导入时**就完成注册，所以不要把它包进 ``main()``
    再调用一次（会重复注册）。
    """
    build_ui()


def run(port: int = 8610, show: bool = True, reload: bool = False,
        auto_connect: bool = False) -> None:
    """启动 NiceGUI 服务。

    :param port: 监听端口
    :param show: 是否自动打开浏览器
    :param reload: 是否开启热重载（开发用）
    :param auto_connect: 服务起来后自动连接 QQ 网关（服务器 / 无人值守部署用）
    """
    patch_nicegui_process_pool()
    if auto_connect:
        def _auto_connect() -> None:
            time.sleep(1.5)
            try:
                get_state().ctl.start_qq()
                print('[aiqq] 已自动连接 QQ 网关。', flush=True)
            except Exception as e:  # noqa: BLE001
                print('[aiqq] 自动连接失败: %s' % e, flush=True)
        threading.Thread(target=_auto_connect, daemon=True,
                         name='aiqq-autoconnect').start()
    ui.run(port=port, show=show, reload=reload, title='AI QQ Friends',
           dark=True, favicon='🤖')


def main() -> None:
    run()
