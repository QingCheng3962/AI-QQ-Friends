"""Flet 版 GUI（Flet 0.28.x）。

替代 ``gui.py`` 的 tkinter 实现。复用同一套业务层：

- :class:`~aafm_qq.controller.Controller` —— 完全不动
- :class:`~aafm_qq.config_forms` —— 控件 ↔ 配置的字段映射（与 UI 无关）
- :class:`~aafm_qq.scopes.ScopeStore` —— 单群 / 单私聊覆盖配置

设计原则
--------
1. **页面即组件**：每个页签是一个 :class:`PageView` 子类，实现 ``load()`` /
   ``gather()``。加一页只需在 :data:`PAGES` 里加一行。
2. **配置只在「保存」时落盘**：页面自己不改 ``config.json``，由 ``App`` 统一
   ``validate()`` + ``save()``。
3. **实时日志**：``Controller.ui_queue`` 由 Flet 的定时器（``page.run_task``）
   轮询拉取，沿用原有「后台线程只入队、UI 线程只出队」的模型，不改业务层。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional

import flet as ft

from . import config_forms as cf
from .config import DEFAULT_BASE_URLS, AppConfig
from .controller import Controller
from .scopes import GROUP, PRIVATE, SECTIONS, ScopeStore

# ----------------------------------------------------------------------
# 主题 / 常量
# ----------------------------------------------------------------------
ACCENT = ft.Colors.CYAN_300
DIM = ft.Colors.GREY_500
OK_COLOR = ft.Colors.GREEN_300
WARN_COLOR = ft.Colors.ORANGE_300
ERR_COLOR = ft.Colors.RED_300
IN_COLOR = ft.Colors.BLUE_200
OUT_COLOR = ft.Colors.GREEN_200
AI_COLOR = ft.Colors.PURPLE_200

PROVIDERS = ['openai', 'deepseek', 'moonshot', 'anthropic', 'ollama']
VIDEO_SOURCE_KEYS = ['anime', 'home', 'hot', 'rank', 'fav']
VIDEO_SOURCE_LABELS = ['番剧追番榜', 'B 站首页推荐', 'B 站热门', 'B 站全站排行', '我的收藏夹']
SEARCH_PROVIDER_KEYS = ['duckduckgo', 'bing', 'custom']
SEARCH_PROVIDER_LABELS = ['DuckDuckGo（免费）', 'Bing（免费）', '自定义 JSON 接口']
SEARCH_MODE_KEYS = ['keywords', 'always']
SEARCH_MODE_LABELS = ['只在关键词命中时搜', '每次回复都搜']

#: 中文标签 ← → 字段名（覆盖界面需要人话）
SECTION_LABELS = {
    'ai': 'AI 源 / 提示词 / 触发',
    'song': '点歌',
    'affinity': '好感度 / 签到',
    'poke': '拍一拍',
    'requests': '自动同意',
    'misc': '视频推荐',
}


# ----------------------------------------------------------------------
# 小工具
# ----------------------------------------------------------------------
def _btn(text: str, on_click, **kw) -> ft.ElevatedButton:
    return ft.ElevatedButton(text, on_click=on_click, **kw)


def _hint(text: str) -> ft.Text:
    return ft.Text(text, size=11, color=DIM, no_wrap=False)


def _section_title(text: str) -> ft.Text:
    return ft.Text(text, size=15, weight=ft.FontWeight.W_600, color=ACCENT)


def _card(content: ft.Control, title: str = '', expand: bool = False) -> ft.Container:
    children: List[ft.Control] = []
    if title:
        children.append(_section_title(title))
    children.append(content)
    return ft.Container(
        content=ft.Column(children, spacing=8, tight=True),
        padding=14,
        border=ft.border.all(1, ft.Colors.with_opacity(0.16, ft.Colors.WHITE)),
        border_radius=10,
        expand=expand,
    )


class PageView(ft.Column):
    """所有页签的基类：负责 load / gather 的契约。"""

    def load(self, cfg: AppConfig) -> None:      # noqa: D401
        """把配置灌进控件。"""

    def gather(self, cfg: AppConfig) -> None:    # noqa: D401
        """把控件写回配置。不要在这里 save。"""


# ----------------------------------------------------------------------
# 连接页
# ----------------------------------------------------------------------
class ConnectPage(PageView):
    def __init__(self, app: 'App') -> None:
        super().__init__(spacing=12, scroll=ft.ScrollMode.AUTO, expand=True)
        self.app = app
        self.ctl: Controller = app.ctl

        self.dd_fw = ft.Dropdown(
            label='启动框架', width=150, value='SnowLuma',
            options=[ft.dropdown.Option('SnowLuma'), ft.dropdown.Option('NapCat')],
            on_change=lambda e: self._on_fw_changed(),
        )
        self.t_launcher = ft.TextField(label='启动路径（留空=自动发现）', expand=True)
        self.dd_mode = ft.Dropdown(
            label='连接模式', width=180, value='forward',
            options=[ft.dropdown.Option('forward', 'forward（连网关）'),
                     ft.dropdown.Option('reverse', 'reverse（监听）')],
        )
        self.t_url = ft.TextField(label='正向地址', value='ws://127.0.0.1:3001',
                                  width=320)
        self.t_token = ft.TextField(label='Access Token', width=320, password=True,
                                    can_reveal_password=True)
        self.t_lhost = ft.TextField(label='反向监听地址', value='0.0.0.0', width=180)
        self.t_lport = ft.TextField(label='端口', value='3002', width=110)
        self.t_groups = ft.TextField(label='群白名单（逗号分隔，留空=全部群）',
                                     expand=True)
        self.t_ignore = ft.TextField(label='忽略群', expand=True)
        self.sw_reconnect = ft.Switch(label='自动重连', value=True)
        self.t_health = ft.TextField(label='在线检测秒', value='30', width=130)

        self.actions = ft.Row([
            _btn('启动框架', lambda e: self._launch()),
            _btn('连接', lambda e: self._connect(), bgcolor=ACCENT),
            _btn('重连', lambda e: self._reconnect()),
            _btn('断开', lambda e: self._disconnect()),
        ], spacing=10)
        self.status_text = ft.Text('未连接', color=DIM)

        self.controls = [
            _card(ft.Column([
                ft.Row([self.dd_fw, self.t_launcher], spacing=10),
                ft.Row([self.dd_mode, self.t_url], spacing=10),
                ft.Row([self.t_token, self.t_lhost, self.t_lport], spacing=10),
                ft.Row([self.t_groups], spacing=10),
                ft.Row([self.t_ignore], spacing=10),
                ft.Row([self.sw_reconnect, self.t_health], spacing=16),
                _hint('SnowLuma/NapCat 会自动发现正在运行的目录并验证 token；'
                      '留空启动路径也能连接，只要它们已在运行。'),
            ], spacing=10), 'OneBot 11 网关'),
            self.actions,
            self.status_text,
        ]

    # -- 框架切换：各自独立保存端点 ------------------------------------
    def _current_fw(self) -> str:
        return 'napcat' if str(self.dd_fw.value).lower().startswith('nap') else 'snowluma'

    def _on_fw_changed(self) -> None:
        fw = self._current_fw()
        # 先保存上一个框架的端点，再载入新的
        prev = getattr(self, '_editing_fw', 'snowluma')
        if prev != fw:
            self._store_endpoint(prev)
            self._editing_fw = fw
            self._fill_endpoint(fw)
            self.safe_update()

    def _store_endpoint(self, fw: str) -> None:
        cf.apply_endpoint(self.ctl.config, fw, {
            'mode': self.dd_mode.value, 'url': self.t_url.value,
            'accessToken': self.t_token.value, 'listenHost': self.t_lhost.value,
            'listenPort': self.t_lport.value, 'launcherPath': self.t_launcher.value,
        })

    def _fill_endpoint(self, fw: str) -> None:
        form = cf.read_endpoint(self.ctl.config, fw)
        self.dd_mode.value = form['mode']
        self.t_url.value = form['url']
        self.t_token.value = form['accessToken']
        self.t_lhost.value = form['listenHost']
        self.t_lport.value = str(form['listenPort'])
        self.t_launcher.value = form['launcherPath']

    def safe_update(self) -> None:
        try:
            self.update()
        except Exception:  # noqa: BLE001
            pass

    # -- 页面契约 ------------------------------------------------------
    def load(self, cfg: AppConfig) -> None:
        self._editing_fw = cfg.framework
        self.dd_fw.value = 'NapCat' if cfg.framework == 'napcat' else 'SnowLuma'
        self._fill_endpoint(cfg.framework)
        self.t_groups.value = ', '.join(cfg.groups or [])
        self.t_ignore.value = ', '.join(cfg.ignoreGroups or [])
        self.sw_reconnect.value = bool(cfg.autoReconnect)
        self.t_health.value = str(cfg.healthCheckSeconds)

    def gather(self, cfg: AppConfig) -> None:
        fw = self._current_fw()
        cfg.framework = fw
        cf.apply_endpoint(cfg, fw, {
            'mode': self.dd_mode.value, 'url': self.t_url.value,
            'accessToken': self.t_token.value, 'listenHost': self.t_lhost.value,
            'listenPort': self.t_lport.value, 'launcherPath': self.t_launcher.value,
        })
        cfg.groups = cf.split_list(self.t_groups.value)
        cfg.ignoreGroups = cf.split_list(self.t_ignore.value)
        cfg.autoReconnect = bool(self.sw_reconnect.value)
        try:
            cfg.healthCheckSeconds = int(self.t_health.value)
        except (TypeError, ValueError):
            cfg.healthCheckSeconds = 30

    # -- 按钮 ---------------------------------------------------------
    def _launch(self) -> None:
        self.app.gather_all()
        self.ctl.launch_framework()

    def _connect(self) -> None:
        self.app.gather_all()
        self.ctl.start_qq()
        self.app.toast('正在连接 QQ 网关…')

    def _reconnect(self) -> None:
        self.app.gather_all()
        self.ctl.restart_qq()
        self.app.toast('正在重连…')

    def _disconnect(self) -> None:
        self.ctl.stop_qq()
        self.app.toast('已断开')

    def set_status(self, text: str, color: str = DIM) -> None:
        self.status_text.value = text
        self.status_text.color = color
        self.safe_update()


# ----------------------------------------------------------------------
# AI 配置页
# ----------------------------------------------------------------------
class AiPage(PageView):
    def __init__(self, app: 'App') -> None:
        super().__init__(spacing=12, scroll=ft.ScrollMode.AUTO, expand=True)
        self.app = app
        self.ctl = app.ctl
        self._w: Dict[str, ft.Control] = {}

        def tf(key: str, label: str, width: Optional[int] = None,
               password: bool = False, multiline: bool = False,
               height: int = 110) -> ft.TextField:
            w = ft.TextField(label=label, width=width, password=password,
                             can_reveal_password=password,
                             multiline=multiline, min_lines=4 if multiline else 1,
                             height=height if multiline else None)
            self._w[key] = w
            return w

        def sw(key: str, label: str) -> ft.Switch:
            w = ft.Switch(label=label)
            self._w[key] = w
            return w

        # --- 大模型 ---
        self.dd_provider = ft.Dropdown(
            label='提供方', width=180, value='openai',
            options=[ft.dropdown.Option(p) for p in PROVIDERS],
            on_change=lambda e: self._on_provider(),
        )
        llm = _card(ft.Column([
            ft.Row([self.dd_provider, tf('ai.model', '模型', 260)], spacing=10),
            tf('ai.baseUrl', 'API 地址'),
            tf('ai.apiKey', 'API 密钥', password=True),
            ft.Row([tf('ai.temperature', '温度', 110),
                    tf('ai.maxTokens', '最大 tokens', 130),
                    tf('ai.timeoutSeconds', '超时秒', 110),
                    tf('ai.retryCount', '重试次数', 110)], spacing=10),
        ], spacing=10), '大模型（OpenAI 兼容 / Anthropic）')

        prompt = _card(ft.Column([
            tf('ai.systemPrompt', '人设提示词', multiline=True, height=130),
        ], spacing=8), '人设 / 提示词')

        rules = _card(ft.Column([
            ft.Row([sw('ai.mentionReply', '被 @ 时回复'),
                    sw('ai.triggerEnabled', '触发词回复'),
                    sw('ai.autoReply', '每条都回复'),
                    tf('ai.autoReplyChance', '概率 %', 100)], spacing=16),
            tf('ai.triggerWord', '触发词（必须开头，逗号分隔多个）'),
            tf('ai.triggerRegex', '触发正则（可选，高级）'),
            ft.Row([sw('ai.atReply', '回复时 @ 对方'),
                    sw('ai.quoteReply', '引用触发消息'),
                    tf('ai.cooldownSeconds', '冷却秒', 100)], spacing=16),
            ft.Row([sw('ai.privateReplyEnabled', '私聊也回复'),
                    sw('ai.privateAlwaysReply', '私聊每条都回')], spacing=16),
        ], spacing=10), '回复规则')

        ctx = _card(ft.Column([
            ft.Row([sw('ai.contextEnabled', '启用上下文'),
                    tf('ai.contextLength', '上下文长度', 120),
                    tf('ai.contextTokenBudget', 'Token 预算', 130)], spacing=16),
            ft.Row([tf('ai.maxReplyMessages', '最大回复条数', 130),
                    tf('ai.maxCharsPerMessage', '单条最大字数', 140)], spacing=10),
        ], spacing=10), '上下文与限制')

        self.dd_search_provider = ft.Dropdown(
            label='搜索来源', width=240, value=SEARCH_PROVIDER_LABELS[0],
            options=[ft.dropdown.Option(l) for l in SEARCH_PROVIDER_LABELS],
        )
        self.dd_search_mode = ft.Dropdown(
            label='什么时候搜', width=240, value=SEARCH_MODE_LABELS[0],
            options=[ft.dropdown.Option(l) for l in SEARCH_MODE_LABELS],
        )
        search = _card(ft.Column([
            sw('ai.searchEnabled', '启用联网搜索'),
            ft.Row([self.dd_search_provider, self.dd_search_mode], spacing=10),
            ft.Row([tf('ai.searchMaxResults', '结果条数', 120),
                    tf('ai.searchTimeoutSeconds', '超时秒', 110)], spacing=10),
            tf('ai.searchKeywords', '自动搜索关键词（逗号分隔）'),
            tf('ai.searchApiUrl', '自定义接口地址（带 {query} 走 GET）'),
            tf('ai.searchApiKey', '自定义接口 Key', password=True),
        ], spacing=10), '联网搜索')

        filters = _card(ft.Column([
            sw('ai.stripTrigger', '回复中移除触发词（防注入自触发）'),
            tf('ai.blockedWords', '违禁词（每行一个，含则整条丢弃）',
               multiline=True),
            tf('ai.blacklist', '黑名单（每行一个 QQ 号）', multiline=True),
        ], spacing=10), '输出过滤')

        self.controls = [llm, prompt, rules, ctx, search, filters]

    def _on_provider(self) -> None:
        prov = self.dd_provider.value or 'openai'
        base = self._w['ai.baseUrl']
        if prov in DEFAULT_BASE_URLS and not (base.value or '').strip():
            base.value = DEFAULT_BASE_URLS[prov]
            self.safe_update()

    def safe_update(self) -> None:
        try:
            self.update()
        except Exception:  # noqa: BLE001
            pass

    def load(self, cfg: AppConfig) -> None:
        form = cf.read_form(cfg)
        self.dd_provider.value = cfg.ai.provider or 'openai'
        for key, widget in self._w.items():
            val = form.get(key)
            if isinstance(widget, ft.Switch):
                widget.value = bool(val)
            else:
                widget.value = '' if val is None else str(val)
        self.dd_search_provider.value = dict(
            zip(SEARCH_PROVIDER_KEYS, SEARCH_PROVIDER_LABELS)).get(
                cfg.ai.searchProvider, SEARCH_PROVIDER_LABELS[0])
        self.dd_search_mode.value = dict(
            zip(SEARCH_MODE_KEYS, SEARCH_MODE_LABELS)).get(
                cfg.ai.searchMode, SEARCH_MODE_LABELS[0])

    def gather(self, cfg: AppConfig) -> None:
        form: Dict[str, Any] = {}
        for key, widget in self._w.items():
            form[key] = widget.value
        form['ai.provider'] = self.dd_provider.value or 'openai'
        form['ai.searchProvider'] = dict(
            zip(SEARCH_PROVIDER_LABELS, SEARCH_PROVIDER_KEYS)).get(
                self.dd_search_provider.value or '', cfg.ai.searchProvider)
        form['ai.searchMode'] = dict(
            zip(SEARCH_MODE_LABELS, SEARCH_MODE_KEYS)).get(
                self.dd_search_mode.value or '', cfg.ai.searchMode)
        cf.apply_form(cfg, form)


# ----------------------------------------------------------------------
# 互动页
# ----------------------------------------------------------------------
class InteractPage(PageView):
    def __init__(self, app: 'App') -> None:
        super().__init__(spacing=12, scroll=ft.ScrollMode.AUTO, expand=True)
        self.app = app
        self.ctl = app.ctl
        self._w: Dict[str, ft.Control] = {}

        def tf(key, label, width=None, password=False, multiline=False):
            w = ft.TextField(label=label, width=width, password=password,
                             can_reveal_password=password, multiline=multiline)
            self._w[key] = w
            return w

        def sw(key, label):
            w = ft.Switch(label=label)
            self._w[key] = w
            return w

        song = _card(ft.Column([
            sw('song.enabled', '启用点歌'),
            ft.Row([tf('song.trigger', '触发词（必须开头）', 180),
                    tf('song.platform', '平台 auto/qq/163', 160),
                    tf('song.cooldownSeconds', '冷却秒', 110),
                    tf('song.timeoutSeconds', '超时秒', 110)], spacing=10),
            tf('song.neteaseCookie', '网易云会员 Cookie（含 MUSIC_U）', password=True),
            _hint('登录网易云会员后 VIP 歌也能解析出完整可播放直链（custom 卡片）。'),
        ], spacing=10), '点歌')

        aff = _card(ft.Column([
            sw('affinity.enabled', '启用好感度'),
            ft.Row([tf('affinity.queryTrigger', '查询触发词', 150),
                    tf('affinity.start', '初始', 100),
                    tf('affinity.maximum', '上限', 100),
                    tf('affinity.gainPerChat', '每次被搭话+', 120),
                    tf('affinity.dailyCap', '每天上限', 110)], spacing=10),
            ft.Row([sw('affinity.promptHint', '影响人设提示词'),
                    sw('affinity.persist', '保存到 affinity.json')], spacing=16),
            ft.Row([sw('affinity.checkinEnabled', '启用每日签到'),
                    tf('affinity.checkinTrigger', '签到触发词', 150),
                    tf('affinity.checkinGain', '签到加', 100)], spacing=10),
        ], spacing=10), '好感度 / 每日签到')

        poke = _card(ft.Column([
            sw('poke.enabled', '启用拍一拍'),
            ft.Row([sw('poke.pokeBack', '被拍就拍回去'),
                    tf('poke.pokeBackChance', '回拍概率%', 120)], spacing=16),
            ft.Row([sw('poke.proactive', '好感度高时主动拍'),
                    tf('poke.affinityThreshold', '好感度≥', 110),
                    tf('poke.proactiveChance', '概率%', 110),
                    tf('poke.cooldownSeconds', '同群冷却秒', 130)], spacing=10),
        ], spacing=10), '拍一拍')

        req = _card(ft.Column([
            sw('requests.enabled', '启用自动同意'),
            ft.Row([sw('requests.friend', '好友申请'),
                    sw('requests.groupInvite', '邀请入群'),
                    sw('requests.groupJoin', '加群申请')], spacing=16),
            sw('requests.respectGroupFilter', '「邀请入群」也遵守群白名单'),
        ], spacing=10), '自动同意')

        self.controls = [song, aff, poke, req]

    def load(self, cfg: AppConfig) -> None:
        form = cf.read_form(cfg)
        for key, widget in self._w.items():
            val = form.get(key)
            widget.value = bool(val) if isinstance(widget, ft.Switch) \
                else ('' if val is None else str(val))

    def gather(self, cfg: AppConfig) -> None:
        cf.apply_form(cfg, {k: w.value for k, w in self._w.items()})


# ----------------------------------------------------------------------
# 杂项页
# ----------------------------------------------------------------------
class MiscPage(PageView):
    def __init__(self, app: 'App') -> None:
        super().__init__(spacing=12, scroll=ft.ScrollMode.AUTO, expand=True)
        self.app = app
        self.ctl = app.ctl
        self._w: Dict[str, ft.Control] = {}

        def tf(key, label, width=None, password=False, multiline=False):
            w = ft.TextField(label=label, width=width, password=password,
                             can_reveal_password=password, multiline=multiline)
            self._w[key] = w
            return w

        def sw(key, label):
            w = ft.Switch(label=label)
            self._w[key] = w
            return w

        self.dd_source = ft.Dropdown(
            label='推荐来源', width=220, value=VIDEO_SOURCE_LABELS[0],
            options=[ft.dropdown.Option(l) for l in VIDEO_SOURCE_LABELS],
        )
        video = _card(ft.Column([
            sw('misc.videoEnabled', '启用视频推荐'),
            ft.Row([tf('misc.videoTrigger', '触发词', 170), self.dd_source], spacing=10),
            ft.Row([tf('misc.videoCount', '每次推几条', 120),
                    tf('misc.videoCooldownSeconds', '全服冷却秒', 130)], spacing=10),
            tf('misc.videoTitle', '抬头文案'),
            tf('misc.videoItemText', '每条文案'),
            ft.Row([tf('misc.videoCoolText', '冷却中提示'),
                    tf('misc.videoFailText', '失败提示')], spacing=10),
            _hint('占位符：{player} {count} {source} {index} {title} {owner} {link} {wait}'),
        ], spacing=10), '视频推荐')

        bili = _card(ft.Column([
            tf('misc.biliCookie', 'B 站 Cookie（整条或 SESSDATA 值）', password=True),
            _hint('只有来源选「我的收藏夹」才需要。在「群/私聊」页可对单个群覆盖此项。'),
        ], spacing=10), 'B 站账号')
        self.controls = [video, bili]

    def load(self, cfg: AppConfig) -> None:
        form = cf.read_form(cfg)
        for key, widget in self._w.items():
            val = form.get(key)
            widget.value = bool(val) if isinstance(widget, ft.Switch) \
                else ('' if val is None else str(val))
        self.dd_source.value = dict(zip(VIDEO_SOURCE_KEYS, VIDEO_SOURCE_LABELS)).get(
            cfg.misc.videoSource, VIDEO_SOURCE_LABELS[0])

    def gather(self, cfg: AppConfig) -> None:
        form = {k: w.value for k, w in self._w.items()}
        form['misc.videoSource'] = dict(
            zip(VIDEO_SOURCE_LABELS, VIDEO_SOURCE_KEYS)).get(
                self.dd_source.value or '', cfg.misc.videoSource)
        cf.apply_form(cfg, form)


# ----------------------------------------------------------------------
# 群 / 私聊 覆盖配置页
# ----------------------------------------------------------------------
class ScopePage(PageView):
    """左侧作用域列表 + 右侧覆盖详情。

    「一个群一个标签页」在群数量增长后会挤压/无法区分同名群，且看不到
    「继承值 vs 覆盖值」的对比，因此采用主从布局。
    """

    def __init__(self, app: 'App') -> None:
        super().__init__(spacing=0, expand=True)
        self.app = app
        self.ctl = app.ctl
        self.store: ScopeStore = app.scopes
        self._kind = GROUP
        self._sid: Optional[str] = None
        self._section_widgets: Dict[str, Dict[str, ft.Control]] = {}
        self._section_switches: Dict[str, ft.Switch] = {}

        self.sel_kind = ft.Dropdown(
            width=130, value='群聊',
            options=[ft.dropdown.Option('群聊'), ft.dropdown.Option('私聊')],
            on_change=lambda e: self._switch_kind(),
        )
        self.lv_scopes = ft.ListView(expand=True, spacing=2)
        self.t_new_sid = ft.TextField(label='群号 / QQ 号', width=180, dense=True)
        left = ft.Container(
            content=ft.Column([
                _section_title('作用域'),
                ft.Row([self.sel_kind], spacing=6),
                self.lv_scopes,
                ft.Row([self.t_new_sid,
                        ft.IconButton(ft.Icons.ADD, tooltip='添加该作用域',
                                      on_click=lambda e: self._add_scope())],
                       spacing=6),
                ft.Row([_btn('刷新群列表', lambda e: self._refresh_from_qq()),
                        _btn('重载文件', lambda e: self._reload_file())],
                       spacing=6, wrap=True),
            ], spacing=8, expand=True),
            width=270, padding=12,
            border=ft.border.only(right=ft.border.BorderSide(
                1, ft.Colors.with_opacity(0.16, ft.Colors.WHITE)),
            ),
        )

        self.title = ft.Text('请选择左侧某个群 / 私聊', size=15,
                             weight=ft.FontWeight.W_600)
        self.body = ft.Column(spacing=12, scroll=ft.ScrollMode.AUTO, expand=True)
        self.footer = ft.Text('', size=11, color=DIM)
        right = ft.Container(
            content=ft.Column([
                self.title,
                _hint('勾选某个分组标题前的开关 = 该分组覆盖全局；'
                      '不勾选则完全继承「AI 配置」页里的默认值。'),
                ft.Divider(height=1),
                self.body,
                self.footer,
            ], spacing=10, expand=True),
            padding=12, expand=True,
        )

        self.controls = [ft.Row([left, right], spacing=0, expand=True)]
        self._build_sections()

    # -- 右侧表单 ------------------------------------------------------
    def _build_sections(self) -> None:
        """按 SECTIONS 生成各分组的控件（同名使用 cf 的字段元信息）。"""
        spec_labels = {
            'ai': [('provider', '提供方'), ('baseUrl', 'API 地址'),
                   ('apiKey', 'API 密钥'), ('model', '模型'),
                   ('temperature', '温度'), ('maxTokens', '最大 tokens'),
                   ('systemPrompt', '人设提示词'),
                   ('triggerWord', '触发词'), ('triggerRegex', '触发正则'),
                   ('mentionReply', '被 @ 回复'), ('autoReply', '每条都回'),
                   ('autoReplyChance', '概率%'),
                   ('atReply', '回复时 @'), ('quoteReply', '引用'),
                   ('cooldownSeconds', '冷却秒'),
                   ('contextEnabled', '启用上下文'),
                   ('contextLength', '上下文长度'),
                   ('contextTokenBudget', 'Token 预算'),
                   ('maxReplyMessages', '最大条数'),
                   ('maxCharsPerMessage', '单条字数'),
                   ('privateReplyEnabled', '私聊也回复'),
                   ('privateAlwaysReply', '私聊每条都回'),
                   ('searchEnabled', '启用搜索'),
                   ('searchKeywords', '搜索关键词'),
                   ('searchProvider', '搜索来源'),
                   ('searchMode', '搜索时机'),
                   ('searchMaxResults', '结果条数'),
                   ('stripTrigger', '移除触发词')],
            'song': [('enabled', '启用点歌'), ('trigger', '触发词'),
                     ('platform', '平台'), ('cooldownSeconds', '冷却秒')],
            'affinity': [('enabled', '启用好感度'), ('queryTrigger', '查询触发词'),
                         ('start', '初始'), ('maximum', '上限'),
                         ('gainPerChat', '每次+'), ('dailyCap', '每天上限'),
                         ('promptHint', '影响提示词'),
                         ('checkinEnabled', '启用签到'),
                         ('checkinTrigger', '签到触发词'),
                         ('checkinGain', '签到+')],
            'poke': [('enabled', '启用拍一拍'), ('pokeBack', '被拍回拍'),
                     ('pokeBackChance', '回拍概率%'),
                     ('proactive', '主动拍'),
                     ('affinityThreshold', '好感度≥'),
                     ('proactiveChance', '概率%'),
                     ('cooldownSeconds', '冷却秒')],
            'requests': [('enabled', '启用自动同意'), ('friend', '好友申请'),
                         ('groupInvite', '邀请入群'), ('groupJoin', '加群申请'),
                         ('respectGroupFilter', '遵守群白名单')],
            'misc': [('videoEnabled', '启用视频推荐'),
                     ('videoTrigger', '触发词'),
                     ('videoSource', '来源'),
                     ('videoCount', '推几条'),
                     ('videoCooldownSeconds', '冷却秒')],
        }
        for section in SECTIONS:
            sw = ft.Switch(label='覆盖全局', value=False,
                           on_change=lambda e, s=section: self._toggle_section(s))
            self._section_switches[section] = sw
            widgets: Dict[str, ft.Control] = {}
            rows: List[ft.Control] = []
            current: List[ft.Control] = []
            for fname, label in spec_labels.get(section, []):
                full = getattr(SECTIONS[section], fname, None)
                is_bool = isinstance(full, bool) or fname.startswith(
                    ('enabled', 'mention', 'autoReply', 'atReply', 'quote',
                     'private', 'strip', 'context', 'search', 'prompt',
                     'persist', 'checkin', 'pokeBack', 'proactive', 'friend',
                     'group', 'respect', 'video'))
                if fname == 'systemPrompt':
                    w: ft.Control = ft.TextField(label=label, multiline=True,
                                                 min_lines=3)
                    rows.append(w)
                elif is_bool:
                    w = ft.Switch(label=label)
                    current.append(w)
                    if len(current) >= 4:
                        rows.append(ft.Row(current, spacing=14, wrap=True))
                        current = []
                else:
                    w = ft.TextField(label=label, width=160)
                    current.append(w)
                widgets[fname] = w
            if current:
                rows.append(ft.Row(current, spacing=14, wrap=True))
            self._section_widgets[section] = widgets
            self.body.controls.append(
                _card(ft.Column([sw] + rows, spacing=8), SECTION_LABELS[section]))

        self.body.controls.append(ft.Row([
            _btn('保存本作用域', lambda e: self._save_scope(), bgcolor=ACCENT),
            _btn('恢复全部继承', lambda e: self._reset_scope()),
            _btn('删除该作用域', lambda e: self._delete_scope()),
        ], spacing=10, wrap=True))

    def _set_section_enabled(self, section: str, on: bool) -> None:
        for w in self._section_widgets.get(section, {}).values():
            try:
                w.disabled = not on
            except Exception:  # noqa: BLE001
                pass

    def _toggle_section(self, section: str) -> None:
        on = bool(self._section_switches[section].value)
        self._set_section_enabled(section, on)
        try:
            self.body.update()
        except Exception:  # noqa: BLE001
            pass

    # -- 左侧列表 ------------------------------------------------------
    def _switch_kind(self) -> None:
        self._kind = GROUP if self.sel_kind.value == '群聊' else PRIVATE
        self._sid = None
        self._refresh_list()
        self._render(None)

    def _refresh_list(self) -> None:
        self.lv_scopes.controls.clear()
        ids: List[tuple] = []
        if self._kind == GROUP:
            names = dict(self.ctl._group_names)       # 已连接群
            for gid, gname in sorted(names.items()):
                ids.append((gid, gname))
        for kind, sid, name in self.store.list_scopes(self._kind):
            if not any(x[0] == sid for x in ids):
                ids.append((sid, name))
        for sid, name in ids:
            has = self.store.has_scope(self._kind, sid)
            label = '%s%s' % (name or sid, '' if name else '')
            self.lv_scopes.controls.append(
                ft.ListTile(
                    title=ft.Text(label, size=13),
                    subtitle=ft.Text(sid, size=11, color=DIM),
                    dense=True,
                    selected=(self._sid == sid),
                    leading=ft.Icon(ft.Icons.TUNE if has
                                    else ft.Icons.CIRCLE_OUTLINED,
                                    size=16, color=ACCENT if has else DIM),
                    on_click=lambda e, s=sid, n=name: self._select(s, n),
                ))
        try:
            self.lv_scopes.update()
        except Exception:  # noqa: BLE001
            pass

    def _select(self, sid: str, name: str = '') -> None:
        self._sid = sid
        if name:
            self.store.set_name(self._kind, sid, name)
        self._render(sid)
        self._refresh_list()

    def _add_scope(self) -> None:
        sid = (self.t_new_sid.value or '').strip()
        if not sid:
            self.app.toast('先填群号 / QQ 号', error=True)
            return
        if not sid.isdigit():
            self.app.toast('只能是数字', error=True)
            return
        self._select(sid)
        self.t_new_sid.value = ''
        try:
            self.update()
        except Exception:  # noqa: BLE001
            pass

    def _refresh_from_qq(self) -> None:
        self._refresh_list()
        self.app.toast('已刷新（群列表来自已连接的 QQ）')

    def _reload_file(self) -> None:
        self.store.load()
        self._refresh_list()
        self._render(self._sid)
        self.app.toast('scopes.json 已重载')

    # -- 右侧渲染 ------------------------------------------------------
    def _render(self, sid: Optional[str]) -> None:
        if sid is None:
            self.title.value = '请选择左侧某个群 / 私聊'
            for section in SECTIONS:
                self._section_switches[section].value = False
                self._set_section_enabled(section, False)
            self._refresh_body()
            return
        kind_label = '群' if self._kind == GROUP else '私聊'
        name = self.store.name_of(self._kind, sid)
        self.title.value = '编辑：%s %s%s' % (kind_label, sid,
                                             ('「%s」' % name) if name else '')
        glob = self.ctl.config
        base_map = {'ai': glob.ai, 'song': glob.song, 'affinity': glob.affinity,
                    'poke': glob.poke, 'requests': glob.requests, 'misc': glob.misc}
        for section in SECTIONS:
            override = self.store.get_fields(self._kind, sid, section)
            on = bool(override)
            if self._kind == PRIVATE and section in ('requests', 'song', 'misc'):
                on = False                       # 私聊无群号，这些段无意义
            self._section_switches[section].value = on
            self._set_section_enabled(section, on)
            base = base_map[section]
            for fname, w in self._section_widgets[section].items():
                val = override.get(fname, getattr(base, fname, ''))
                if isinstance(w, ft.Switch):
                    w.value = bool(val)
                else:
                    w.value = '' if val is None else str(val)
        self._refresh_body()

    def _refresh_body(self) -> None:
        total_g = len(self.store.list_scopes(GROUP))
        total_p = len(self.store.list_scopes(PRIVATE))
        self.footer.value = '%d 个群、%d 个私聊有自定义配置 · scopes.json %s' % (
            total_g, total_p, '已保存' if self.store.list_scopes() else '为空')
        try:
            self.body.update()
            self.title.update()
            self.footer.update()
        except Exception:  # noqa: BLE001
            pass

    # -- 保存 ----------------------------------------------------------
    def _collect_section(self, section: str) -> Dict[str, Any]:
        """把该分组控件读成 dict；只保留真正填了的字段。"""
        base_map = {'ai': self.ctl.config.ai, 'song': self.ctl.config.song,
                    'affinity': self.ctl.config.affinity,
                    'poke': self.ctl.config.poke,
                    'requests': self.ctl.config.requests,
                    'misc': self.ctl.config.misc}
        base = base_map[section]
        out: Dict[str, Any] = {}
        if not self._section_switches[section].value:
            return out
        for fname, w in self._section_widgets[section].items():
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
            self.app.toast('先选一个作用域', error=True)
            return
        for section in SECTIONS:
            skip = self._kind == PRIVATE and section in ('requests', 'song', 'misc')
            if skip:
                continue
            vals = self._collect_section(section)
            self.store.set_section(self._kind, self._sid, section, vals)
        self.store.save()
        self._render(self._sid)
        self._refresh_list()
        self.app.toast('已保存作用域 %s' % self._sid)

    def _reset_scope(self) -> None:
        if not self._sid:
            return
        self.store.delete_scope(self._kind, self._sid)
        self.store.save()
        self._render(self._sid)
        self._refresh_list()
        self.app.toast('已恢复为全部继承全局')

    def _delete_scope(self) -> None:
        self._reset_scope()

    # -- 页面契约 ------------------------------------------------------
    def load(self, cfg: AppConfig) -> None:
        self._refresh_list()
        self._render(self._sid)

    def gather(self, cfg: AppConfig) -> None:
        # 覆盖配置独立于 config.json：这里不写回 AppConfig
        return


# ----------------------------------------------------------------------
# 日志页
# ----------------------------------------------------------------------
class LogPage(PageView):
    def __init__(self, app: 'App') -> None:
        super().__init__(spacing=8, expand=True)
        self.app = app
        self.ctl = app.ctl
        self.lv = ft.ListView(expand=True, spacing=2, auto_scroll=True)
        self.t_gid = ft.TextField(label='群号', width=150, dense=True)
        self.t_text = ft.TextField(label='内容', expand=True, dense=True)
        self.controls = [
            ft.Container(content=self.lv, expand=True, padding=8,
                         border=ft.border.all(1, ft.Colors.with_opacity(
                             0.16, ft.Colors.WHITE)),
                         border_radius=10),
            ft.Row([self.t_gid, self.t_text,
                    _btn('手动发送', lambda e: self._manual_send())], spacing=8),
        ]

    def _manual_send(self) -> None:
        gid = (self.t_gid.value or '').strip()
        text = (self.t_text.value or '').strip()
        if not gid or not text:
            return
        if self.ctl.send_manual(gid, text):
            self.app.toast('已发送')
            self.t_text.value = ''
            try:
                self.update()
            except Exception:  # noqa: BLE001
                pass
        else:
            self.app.toast('发送失败：QQ 引擎未连接', error=True)

    def append_line(self, line: str, level: str = 'info') -> None:
        color = {'in': IN_COLOR, 'out': OUT_COLOR, 'warn': WARN_COLOR,
                 'error': ERR_COLOR, 'ai': AI_COLOR}.get(level, None)
        self.lv.controls.append(ft.Text(line, size=11, selectable=True,
                                        color=color, font_family='Consolas'))
        # 防止长时间运行后控件无限增长
        if len(self.lv.controls) > 3000:
            del self.lv.controls[:1000]
        try:
            self.lv.update()
        except Exception:  # noqa: BLE001
            pass


# ----------------------------------------------------------------------
# 主应用
# ----------------------------------------------------------------------
class App:
    PAGES = [('连接', ft.Icons.LINK), ('AI 配置', ft.Icons.SMART_TOY),
             ('互动', ft.Icons.CELEBRATION), ('杂项', ft.Icons.EXTENSION),
             ('群/私聊', ft.Icons.TUNE), ('日志', ft.Icons.ARTICLE)]

    def __init__(self, page: ft.Page) -> None:
        self.page = page
        self.ctl = Controller()
        self.scopes = ScopeStore(on_log=self.ctl._log)
        # 让 AiBot / Interactions 能查到覆盖配置
        try:
            self.ctl.attach_scopes(self.scopes)
        except AttributeError:
            pass

        page.title = 'AI QQ Friends'
        page.theme_mode = ft.ThemeMode.DARK
        page.theme = ft.Theme(color_scheme_seed=ACCENT)
        page.padding = 0
        page.window_width = 1180
        page.window_height = 820
        page.window_min_width = 900
        page.window_min_height = 600
        self._build()

    # -- 装配 ----------------------------------------------------------
    def _build(self) -> None:
        self.sw_ai = ft.Switch(label='AI 群友开关', value=False,
                               on_change=lambda e: self._on_ai_toggle())
        self.status = ft.Text('未连接', color=DIM, size=12)
        appbar = ft.Container(
            content=ft.Row([
                ft.Text('AI QQ Friends', size=16, weight=ft.FontWeight.BOLD,
                        color=ACCENT),
                ft.VerticalDivider(width=1),
                _btn('连接', lambda e: self.pages[0]._connect()),
                _btn('断开', lambda e: self.pages[0]._disconnect()),
                self.sw_ai,
                _btn('重开上下文', lambda e: self._clear_ctx()),
                _btn('保存设置', lambda e: self._save(), bgcolor=ACCENT),
                ft.Container(expand=True),
                self.status,
            ], spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            padding=ft.padding.symmetric(horizontal=14, vertical=8),
        )

        self.pages: List[PageView] = [
            ConnectPage(self), AiPage(self), InteractPage(self),
            MiscPage(self), ScopePage(self), LogPage(self),
        ]
        self.rail = ft.NavigationRail(
            selected_index=0,
            label_type=ft.NavigationRailLabelType.ALL,
            min_width=90, min_extended_width=180,
            destinations=[ft.NavigationRailDestination(
                icon=icon, label=label) for label, icon in self.PAGES],
            on_change=self._on_rail_change,
        )
        self.content = ft.Container(content=self.pages[0], expand=True, padding=14)
        self.page.add(
            appbar,
            ft.Divider(height=1),
            ft.Row([self.rail, ft.VerticalDivider(width=1), self.content],
                   expand=True, spacing=0),
        )
        self.load_all()

    def _on_rail_change(self, e) -> None:
        idx = e.control.selected_index
        self.content.content = self.pages[idx]
        try:
            self.content.update()
        except Exception:  # noqa: BLE001
            pass
        # 切到群/私聊页时刷新一下（群列表可能变了）
        if idx == 4:
            self.pages[4].load(self.ctl.config)

    # -- 配置往返 ------------------------------------------------------
    def load_all(self) -> None:
        for p in self.pages:
            try:
                p.load(self.ctl.config)
            except Exception as e:  # noqa: BLE001
                self.ctl.notify('界面载入出错: %s' % e, 'warn')
        self.sw_ai.value = bool(self.ctl.config.ai.enabled)
        self.page.update()

    def gather_all(self) -> None:
        for p in self.pages:
            try:
                p.gather(self.ctl.config)
            except Exception as e:  # noqa: BLE001
                self.ctl.notify('界面读取出错: %s' % e, 'warn')
        self.ctl.config.validate()

    def _save(self) -> None:
        self.gather_all()
        self.ctl.config.save()
        self.scopes.save()
        self.ctl.reload_ai()
        self.toast('设置已保存')

    def _on_ai_toggle(self) -> None:
        self.gather_all()
        self.ctl.set_ai_enabled(bool(self.sw_ai.value))

    def _clear_ctx(self) -> None:
        self.ctl.clear_context()
        self.toast('上下文已清空')

    def toast(self, message: str, error: bool = False) -> None:
        self.page.snack_bar = ft.SnackBar(
            content=ft.Text(message, color=ft.Colors.WHITE),
            bgcolor=ERR_COLOR if error else ft.Colors.with_opacity(0.9, ft.Colors.GREY_800),
        )
        self.page.snack_bar.open = True
        self.page.update()
        self.ctl.notify(message, 'warn' if error else 'info')

    # -- 事件泵 --------------------------------------------------------
    async def pump(self) -> None:
        """由 page.run_task 调用的常驻协程：拉取 Controller 的 UI 事件。"""
        import asyncio
        log_page: LogPage = self.pages[5]
        connect_page: ConnectPage = self.pages[0]
        while True:
            any_change = False
            for ev in self.ctl.drain_ui():
                kind = ev.get('kind')
                if kind == 'log':
                    log_page.append_line(ev.get('line') or '',
                                         ev.get('level') or 'info')
                elif kind == 'status':
                    st = ev.get('state')
                    if st == 'connected':
                        sid = ev.get('selfId') or ''
                        self.ctl.set_self_id(sid)
                        connect_page.set_status('QQ 已连接 %s' % sid, OK_COLOR)
                        self.status.value = '已连接 %s' % sid
                        self.status.color = OK_COLOR
                    elif st == 'connecting':
                        connect_page.set_status('QQ 连接中…', WARN_COLOR)
                        self.status.value = '连接中…'
                        self.status.color = WARN_COLOR
                    else:
                        connect_page.set_status('QQ 未连接', DIM)
                        self.status.value = '未连接'
                        self.status.color = DIM
                    any_change = True
                elif kind == 'restricted':
                    connect_page.set_status('QQ 受限/离线', ERR_COLOR)
                    self.status.value = 'QQ 受限/离线'
                    self.status.color = ERR_COLOR
                    any_change = True
            if any_change:
                try:
                    self.status.update()
                except Exception:  # noqa: BLE001
                    pass
            try:
                self.ctl.log_saver.maybe_roll()
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(0.15)

    def on_close(self) -> None:
        try:
            self.gather_all()
            self.scopes.save()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.ctl.shutdown()
        except Exception:  # noqa: BLE001
            pass


def main(page: ft.Page) -> None:
    app = App(page)

    async def _pump() -> None:
        await app.pump()

    page.on_close = lambda e: app.on_close()
    page.run_task(_pump)


def run() -> None:
    ft.app(target=main)
