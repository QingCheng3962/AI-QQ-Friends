# AI QQ Friends 改造方案：per-scope 配置层

> 目标：让**单个群聊**和**单个私聊对象**可以覆盖全局 `config.json` 的配置（AI 源、提示词、触发方式、上下文、互动开关、联网搜索），不填则继承全局默认。
> 存储：独立文件 `scopes.json`，与 `config.json` 解耦——**清空 config 不会丢群配置**。

---

## 一、先说三条约束（决定设计，不是可选）

### 约束 1：`AiBot` 只拿到 `config.ai` 一个子对象

`controller.py:42` 构造时传的是 `self.config.ai`，不是整个 `AppConfig`：

```python
self.ai = AiBot(self.config.ai, self._ai_send, self._log, ...)
```

所以**互动开关（点歌/签到/视频/拍一拍/自动同意）无法在 `AiBot` 内部被按群覆盖**——它根本看不到 `config.song`、`config.poke`。而 `Interactions` 持有的是完整 `AppConfig`（`interactions.py:40`），拍一拍在 `Controller` 里读 `self.config.poke`。

**结论**：覆盖解析必须有**两个注入点**，不能只有一个：
- `AiBot` 侧 → 覆盖 `AiConfig`（AI 源 / 提示词 / 触发 / 上下文 / 搜索 / 字数和条数 / 冷却）
- `Controller` + `Interactions` 侧 → 覆盖互动开关（点歌 / 签到 / 视频 / 拍一拍 / 自动同意）

### 约束 2：`_handle` 里 `self.config` 被读 8 次，必须绑定成局部变量

`ai_bot.py:236-292` 中 `self.config.enabled`、`.cooldownSeconds`、`.quoteReply`、`.atReply` 都直接读 `self.config`。如果只让 `_should_reply` 用覆盖配置，会出现**「触发判定用了群配置，但冷却/引用/@ 仍用全局配置」**的撕裂状态。

**结论**：`_handle` 开头解析一次 `cfg = self._effective(ev)`，之后全程用 `cfg`。这是本次改造**最容易写错、也最必须做对**的一点。

### 约束 3：`_should_reply` 已有分支顺序 bug，改造前必须先修

`ai_bot.py:198-213` 的 `elif` 让「被 @ 回复」只对群聊生效，且 `privateAlwaysReply=False` 时会**掉进群聊触发词判断**（含 `triggerRegex` 任意位置匹配）。实测：私聊「今天天气咋样」+ `triggerRegex='天气'` → 返回 `True`。

覆盖配置会让这个问题**成倍放大**（每个群可能有不同 regex）。必须先修，否则是在 bug 上叠功能。

---

## 二、配置合并模型：三态而非布尔

最核心的设计决策。**不能用「三态布尔」**（继承 / 开 / 关），因为 `False` 和「用户没填」在 Python 里都是 falsy，`if v: use_override else: use_global` 会把「用户显式关闭」误判成「未配置」。

采用 **`Omit` 哨兵**：

```python
class _OmitType:
    _instance = None
    def __repr__(self): return 'OMIT'

OMIT = _OmitType()
```

`schema` 决定每个字段的默认值就是 `OMIT`；用户填过的字段才变成具体值。合并时：

```python
def merge(base, override_dict, cls):
    kwargs = {}
    for f in fields(cls):
        v = override_dict.get(f.name, OMIT)
        kwargs[f.name] = getattr(base, f.name) if v is OMIT else v
    out = cls(**kwargs)
    out.validate()
    return out
```

这样「显式设 `cooldownSeconds=0`（关掉冷却）」和「没填（继承全局）」被正确区分。

**JSON 里的表示**：未配置的字段**直接不写进 `scopes.json`**（不是写 `null`）。读盘时缺失键 → `OMIT`。这是最干净的做法，也让人手编辑该文件时语义直观。

---

## 三、`scopes.json` 结构

```json
{
  "version": 1,
  "groups": {
    "123456789": {
      "name": "我的测试群",
      "ai": {
        "provider": "deepseek",
        "model": "deepseek-chat",
        "systemPrompt": "这是技术群，回答要严谨，可以长一点。",
        "triggerWord": "[bot]",
        "cooldownSeconds": 0
      },
      "interactions": {
        "song":     { "enabled": false },
        "video":    { "enabled": false },
        "affinity": { "enabled": true, "checkinEnabled": false },
        "poke":     { "enabled": false },
        "requests": { "enabled": false }
      }
    }
  },
  "privates": {
    "10001": {
      "name": "小明",
      "ai": { "model": "deepseek-reasoner", "privateAlwaysReply": false }
    }
  }
}
```

设计要点：
- `groups` / `privates` 分开，键是 QQ 号字符串。不用 `group:123` 前缀，避免和群号混淆。
- `name` 只用于 GUI 显示，属于元数据，不参与合并（群名会变，不能当身份）。
- `interactions` 下按子模块分组，与现有 `SongConfig` / `PokeConfig` / `AffinityConfig` / `MiscConfig(video)` / `RequestConfig` 对应，**复用现有 dataclass**，不新造一套。

---

## 四、解析器 `scopes.py`

```python
class ScopeStore:
    """按 (kind, id) 存取覆盖配置，并提供生效配置解析。"""

    def __init__(self, path=SCOPES_FILE, on_log=None): ...

    # 读 —— 每次事件都调用，必须快，纯内存 + 字典查找
    def get(self, kind: str, scope_id: str) -> dict | None
    def effective_ai(self, base: AiConfig, kind, scope_id) -> AiConfig
    def effective_song(self, base, kind, scope_id) -> SongConfig
    def effective_poke(self, base, kind, scope_id) -> PokeConfig
    def effective_affinity(self, base, kind, scope_id) -> AffinityConfig
    def effective_misc(self, base, kind, scope_id) -> MiscConfig
    def effective_requests(self, base, kind, scope_id) -> RequestConfig

    # 写 —— GUI 调用
    def set(self, kind, scope_id, section, updates: dict) -> None
    def clear_field(self, kind, scope_id, section, field) -> None
    def delete(self, kind, scope_id) -> None
    def save(self) -> None
```

**性能**：`effective_*` 每次消息都要调用。不能每次都 `merge` 出完整 dataclass——改配置的群是少数，绝大多数群走全局。

优化：**无覆盖时直接返回全局对象本身**（零分配、零拷贝）：

```python
def effective_ai(self, base, kind, scope_id):
    ov = self._lookup(kind, scope_id, 'ai')
    if not ov:                      # 没配 → 原样返回全局对象
        return base
    return merge(base, ov, AiConfig)
```

有覆盖的群才 `merge`。为避免每条消息都 merge，再按「覆盖字典的版本号」做一层缓存，`set()` 时递增版本号失效缓存。

**线程安全**：`AiBot` 工作线程、`Controller` 事件线程、GUI 主线程都会读。用 `threading.RLock` 保护；`effective_*` 返回的是**新对象或共享只读的全局对象**，调用方不得原地改它。

---

## 五、注入点改造

### 5.1 `AiBot`

```python
def __init__(self, config, send_group, on_log, affinity=None,
             send_private=None, scopes=None):
    ...
    self._scopes = scopes          # ScopeStore | None

def _effective(self, ev) -> AiConfig:
    if self._scopes is None:
        return self.config
    kind, sid = self._scope_key(ev)
    return self._scopes.effective_ai(self.config, kind, sid)

@staticmethod
def _scope_key(ev):
    return ('private', str(ev.get('userId'))) if ev.get('isPrivate') \
           else ('group', str(ev.get('groupId')))
```

`_handle` 改为：

```python
def _handle(self, ev):
    cfg = self._effective(ev)              # ← 唯一入口，绑定一次
    ...
    if not cfg.enabled or not self._should_reply(ev, cfg):
        return
    cooldown = int(cfg.cooldownSeconds or 0)
    ...
    reply = self._ask(conv, sender, content, user_id,
                      aff_key=aff_key, is_private=is_private, cfg=cfg)
    reply = self._sanitize_reply(reply, cfg)
    quote = ... if cfg.quoteReply else ''
    at = user_id if cfg.atReply else ''
```

`_should_reply` / `_ask` / `_sanitize_reply` / `_split_reply` / `_build_history` / `_compile_triggers` 全部**显式接收 `cfg` 参数**（不再读 `self.config`）。这一步是机械但必须的改动，共约 12 处。

**上下文 buffer 的 key**：现在是 `group:xxx` / `private:xxx`，覆盖配置不影响 key，**无需改**。但 `contextLength` 改成按群之后，`_context()` 的 `maxlen` 要按生效配置算——注意 `_context()` 里 `deque` 重建会截断历史，改 `contextLength` 后只保留最新 N 条（现状已如此）。

### 5.2 `Controller`

拍一拍 / 自动同意在 `Controller` 里：

```python
def _on_poke(self, ev):
    cfg = self._scopes.effective_poke(self.config.poke, 'group', gid) if self._scopes else self.config.poke
def _on_request(self, ev):
    rc = self._scopes.effective_requests(self.config.requests, 'group', gid) ...
```

**注意 `_on_request` 的坑**：好友申请**没有 groupId**，只能用全局配置；`groupInvite` 有 groupId 可用群覆盖；`groupJoin` 的 `group_id` 是「要加入的群」，不是「机器人所在群」——语义上应该用全局配置，别错误地套用覆盖。

### 5.3 `Interactions`

```python
def handle(self, ev):
    kind, sid = ('private', ...) if ... else ('group', ...)
    song_cfg = self._eff(self.config.song, kind, sid)
    ...
```

点歌 / 视频 / 签到 / 好感度四处的开关都改读生效配置。`Affinity` 实例持有的是 `config.affinity`，需要 `load()` 时能切换到生效配置——但 `Affinity` 按 `(group_id, user_id)` 存数据，覆盖只影响 `start`/`maximum`/`dailyCap`/`gainPerChat` 等**规则**。由于这些值在 `add()` 里读取，最简做法是 `add()` 时传入生效配置而非从 `self.config` 读。

---

## 六、GUI 改造：新增「群 / 私聊」页

### 6.1 为什么不按「一个群一个标签页」

你提到「增加 QQ 的标签页，做上对应的群聊、私聊配置」。如果每个群一个 `ttk.Notebook` 标签，**群多了标签会挤爆**（几百个群不可能）。而且群名会变、新群会加。

采用**「列表 + 右侧详情」主从布局**，这是这类配置的通用解法：

```
┌─ 群 / 私聊配置 ──────────────────────────────────────────────────┐
│ ┌ 左：作用域列表 ───────┐ ┌ 右：该作用域的覆盖项 ──────────────┐ │
│ │ [群聊]  (o) 全部群   │ │ 作用域：群 123456789  我的测试群     │ │
│ │        测试群 123…  ● │ │ ─────────────────────────────────── │ │
│ │        技术群 456…    │ │ 继承全局（勾选=不覆盖，灰掉整行）   │ │
│ │ [私聊]  小明 10001    │ │ ☑ AI 源                            │ │
│ │        小红 10002     │ │   提供方 ( ) 模型  覆盖值…         │ │
│ │                       │ │ ☐ 提示词                           │ │
│ │ [＋ 添加群/私聊] [刷新]│ │ ☐ 触发方式  …                      │ │
│ │                       │ │ ☐ 上下文与限制 …                   │ │
│ │                       │ │ ☐ 互动开关 …                       │ │
│ │                       │ │ ☐ 联网搜索 …                       │ │
│ │                       │ │ [保存本作用域] [恢复全部继承] [删除]│ │
│ └───────────────────────┘ └─────────────────────────────────────┘ │
│ [从已连接群列表一键添加 ▾]                                        │
└───────────────────────────────────────────────────────────────────┘
```

**关键交互：每个分组一个「继承全局」勾选框**。勾上时整个分组控件 `state='disabled'` 且显示全局值（灰色），取消勾选才启用可编辑。这直接满足「不填就用 config 默认项」，且对用户来说是「我知道我在覆盖什么」的最直观表达。

实现要点：
- 用 `ttk.Checkbutton` + 一个 `_sync_group_state()` 统一控制该组所有 widget 的 `state`。tkinter 里 `ttk.Entry`/`ttk.Combobox` 支持 `state`，`ttk.Frame` 不支持 → 遍历子控件。
- 「全部群」是一个**虚拟作用域**，只读展示全局值，防止用户以为能在那里改全局（改全局去「AI 配置」页）。
- 左侧列表数据源：已连接的群（`controller._group_names`）+ `scopes.json` 里已配的群（可能已退群，要能删）。
- 「从已连接群列表一键添加」：把 `get_group_list` 拉到的群做成下拉，避免手输群号。

### 6.2 同时要修的 GUI 现有问题

`gui.py` 现在 **1172 行**，5 个标签页全在一个 `App` 类里，且有个**实际 bug**：

`_editing_fw` 机制（`gui.py:567-600`）用来切换 SnowLuma/NapCat 时保存各自端点。但 `_gather()` 在 `gui.py:723` 用的是 `self._editing_fw`，而 `_on_fw_changed` 只在下拉框变更时更新它。如果程序以 napcat 启动，`_load_config` 设了 `_editing_fw='napcat'`——这没问题；但如果用户在**没切换下拉框**的情况下改了点东西，`_save_endpoint` 存的是当前 `_editing_fw`，**与 `var_fw` 可能不一致**。加新标签页之前建议先抽一个 `EndpointEditor` 类把这块包好，否则新页面会和它抢 `_gather()`。

**重构建议**：把每个标签页拆成独立类（`ConnectTab` / `AiTab` / `InteractTab` / `MiscTab` / `ScopesTab` / `LogTab`），各自实现 `load(cfg)` / `gather(cfg)` 两个方法，`App` 只负责 `notebook` 装配和遍历调用。这样 1172 行降到每页 100-200 行，且新增「群/私聊」页不再需要改 `App._load_config` / `App._gather`（现在是 300 行手写赋值）。

---

## 七、迁移与兼容

1. `scopes.json` 不存在 → 空 store，行为与现在**完全一致**（零风险上线）。
2. `config.json` 无 `scopes` 段 → 不用改 `AppConfig`，`ScopeStore` 完全独立。
3. 版本号 `"version": 1`，将来结构变化时迁移。
4. `ScopeStore.load()` 遇到坏 JSON → 记日志 + 空 store，**绝不阻断启动**（沿用 `AppConfig.load` 的容错风格）。
5. 写盘用**原子替换**（写 `.tmp` 再 `os.replace`），避免 GUI 保存时崩溃导致 `scopes.json` 半截损坏——这是我建议补的，现有 `AppConfig.save()` 是直接覆写，其实也有同样风险。

---

## 八、实施顺序（每步可独立验证）

| 步骤 | 内容 | 验证方式 |
|---|---|---|
| 0 | 修 `_should_reply` 分支顺序 bug | 单元测试真值表（不需要 QQ） |
| 1 | `scopes.py`：`OMIT` / `merge` / `ScopeStore` | 纯函数单测：合并语义、显式 False、显式 0 |
| 2 | `AiBot` 显式传 `cfg`（12 处） | 现有行为回归：无覆盖时结果必须与改造前逐位一致 |
| 3 | `Controller` / `Interactions` 注入 | 单测：开关关闭时 `handle()` 返回 False |
| 4 | GUI 重构为分页类 + `ScopesTab` | 手动点击：勾继承→灰掉；取消→可编辑；保存后 `scopes.json` 结构正确 |
| 5 | `AppConfig.save` 原子化 | 断电模拟（写一半杀掉进程）后文件仍可解析 |

**先做 0-3 再做 4**：GUI 是最后一层，前面的层没测通之前不要动界面，否则 bug 会被 GUI 掩盖。

---

## 九、需要你拍板的三个点

1. **覆盖粒度再确认**：你选了全部 6 组。但「自动同意」在私聊作用域**无意义**（私聊没有群号），我建议：`requests` 只在**群作用域**出现，私聊页隐藏该项。
2. **互动开关的「点歌/视频」是群聊专属**，私聊页也应隐藏（现在 `interactions.handle()` 开头就 `if not group_id: return False`）。要不要在私聊也支持点歌？
3. **`apiKey` 群级覆盖**：意味着一个群里可以配一个独立密钥。GUI 里这个字段是否要 `show='*'` 遮罩 + 「显示」按钮？我倾向**遮罩**，但要注意别在日志里打印。

---

## 十、已实测验证（可直接运行）

两个设计判断已用可执行脚本验证，不是纸面推理：

### `docs/scope_proto.py` — 三态合并语义

```
python docs/scope_proto.py     # 退出码 0 = 全部通过
```

验证了 8 组用例，其中最关键的是**第 3/4 组对比**：

| 写法 | `cooldownSeconds: 0` 的结果 | `atReply: false` 的结果 |
|---|---|---|
| `v if v else base` （朴素，有 bug） | 5（被吞掉） | True（被吞掉） |
| OMIT 三态（本方案） | **0** | **False** |

这证明：**如果不用 OMIT 哨兵，「显式关闭」这个最常用的群级需求就无法实现**。不是风格问题，是功能问题。

同时验证了：merge 无副作用（不改 `base`）、未知字段名抛 `KeyError`（手改 JSON 打错字不会被静默吞掉）、`bool(OMIT)` 抛 `TypeError`（把「误用真值判断」变成开发期就炸的错误）、合并后重新 `validate()` 能钳位越界值。

### `docs/scope_bug_proof.py` — 分支顺序 bug 的放大效应

```
python docs/scope_bug_proof.py
```

实测结果：**群级配置的 `triggerRegex` 会泄漏到私聊**。

```
场景：群 A 配了触发正则「天气」
     用户在私聊说「今天天气咋样」  →  should_reply = True   ← bug
```

群 A/B/C 各配不同 regex，三条全部泄漏到私聊。在只做全局配置时这只是个小毛病；一旦每群可配独立正则，**每个群的规则都会污染私聊**，且随群数增加而难以排查。

这就是「步骤 0 必须先修 `_should_reply`」的实证依据，而不是我拍脑袋排的顺序。

---

## 十一、风险

- **`AiBot` 改造是机械但广的改动**，12 处读取点漏一处就会出现「部分配置生效、部分没生效」的诡异行为。我建议改造后加一个**快照测试**：对同一 `ev` 用全局配置和覆盖配置分别跑 `_handle`，断言哪些字段被读、读到的是什么（用 mock LLM 记录入参即可，不调网络）。
- **每群独立 `contextLength` 会重建 deque**：用户在 GUI 把一个群的上下文从 40 调到 5，会立刻丢掉 35 条历史。这是现状行为，但配了覆盖后更容易误触，建议 GUI 上加提示。
- **热更新**：`scopes.json` 保存后需要让运行中的 `AiBot` 立刻生效。`AiBot.config` 是引用传递，`ScopeStore` 内部加锁即可实时生效；但若用户在外部手改 `scopes.json`，需要重载——建议加「重新读取」按钮或文件 mtime 轮询。
