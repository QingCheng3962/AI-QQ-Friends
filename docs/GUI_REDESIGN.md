# GUI 改造设计稿

> 配套 [PER_SCOPE_CONFIG_PLAN.md](PER_SCOPE_CONFIG_PLAN.md)。回答「怎么加 QQ 的群聊/私聊配置页」和「为什么不能真的一个群一个标签页」。

---

## 一、先回答你的原问题：能不能「一个群一个标签页」

**不能，建议换成主从布局。** 理由是硬性的：

1. **群数量无上限。** `ttk.Notebook` 横向排标签，10 个以后就开始挤压、20 个以上滚不动，而实际使用中加几十个群很常见。
2. **群是动态的。** 机器人被拉进新群、被踢出群，标签页要动态增删，用户正在编辑的页面可能突然消失。
3. **群名会变、会同名。** 标签只能显示群名，两个「摸鱼群」无法区分，必须显示群号 → 标签更挤。
4. **对比是核心需求。** 用户要配的是「这个群和默认有什么不同」，需要**同时看到继承值和覆盖值**。并排的标签页反而看不到对比。

**替代方案：左侧作用域列表 + 右侧详情**（下面有 ASCII 稿）。视觉上仍然是「QQ 标签页」的感觉——因为它是 `ttk.Notebook` 里新增的一个页签，只是页内用主从布局。

如果你的场景**确定只有 3-5 个群**且不会变，那么固定标签页是可行的，我可以加一个开关：`群数 ≤ 5 时用标签页，否则用列表`。但不建议——两套 UI 代码要维护，收益很小。

---

## 二、改造前必须先抽的公共件：`PageTab` 基类

现状 `gui.py` 1172 行、5 个页全塞在 `App` 里，且 `_load_config()` 和 `_gather()` 各约 130 行**手写赋值**。再加一页会直接失控。

抽基类：

```python
class PageTab(ttk.Frame):
    """每个标签页实现 load() / gather()，App 只管装配与遍历。"""

    def load(self, cfg: AppConfig) -> None:
        """把配置灌进控件。"""
        raise NotImplementedError

    def gather(self, cfg: AppConfig) -> None:
        """把控件写回配置。**不允许**在内部调用 cfg.save()。"""
        raise NotImplementedError

    def is_dirty(self) -> bool:
        return False
```

`App` 侧从 260 行手写变成：

```python
self.tabs = [ConnectTab(nb), AiTab(nb), InteractTab(nb),
             MiscTab(nb), ScopesTab(nb), LogTab(nb)]

def _load_config(self):
    for t in self.tabs:
        t.load(self.controller.config)

def _gather(self):
    for t in self.tabs:
        t.gather(self.controller.config)
    self.controller.config.validate()
    self.controller.config.save()
```

**顺带修掉现有 bug**：`_editing_fw` 与 `var_fw` 可能不一致（`gui.py:568/723`）。抽成 `EndpointEditor` 类，内部持有 `var_fw` 和两个端点的引用，`gather()` 时按 `var_fw` 决定写哪个，不再依赖一个可能失同步的 `_editing_fw`。

---

## 三、`ScopesTab` 布局稿（1024×720 下）

```
┌ 群 / 私聊 配置 ─────────────────────────────────────────────────────────────┐
│ ┌ 作用域 ──────────────────┐ ┌ 详情 ───────────────────────────────────────┐ │
│ │ ▸ 群聊                    │ │ 编辑：群 123456789「我的测试群」            │ │
│ │   ● 全部群（默认）        │ │ ┌────────────────────────────────────────┐ │ │
│ │     我的测试群 123456789  │ │ │ ☑ AI 源                                │ │ │
│ │     技术群 987654321      │ │ │   提供方 [deepseek ▾]                  │ │ │
│ │ ▸ 私聊                    │ │ │   API 地址 [https://api.deepseek.com/v1]│ │ │
│ │     小明 10001            │ │ │   API 密钥 [****] [显示]               │ │ │
│ │                           │ │ │   模型     [deepseek-chat          ]   │ │ │
│ │                           │ │ │   温度 [0.7] 最大tokens [1024]         │ │ │
│ │                           │ │ ├────────────────────────────────────────┤ │ │
│ │                           │ │ │ ☐ 基础提示词                            │ │ │
│ │                           │ │ │   ┌──────────────────────────────────┐ │ │
│ │                           │ │ │   │ 全局人设（灰色不可编辑）....       │ │ │
│ │                           │ │ │   └──────────────────────────────────┘ │ │ │
│ │                           │ │ ├────────────────────────────────────────┤ │ │
│ │                           │ │ │ ☐ 触发方式                              │ │ │
│ │                           │ │ │   ☑触发词 [AI]  ☐被@ ☐每条都回 [100]% │ │ │
│ │                           │ │ │   触发正则 [              ]            │ │ │
│ │                           │ │ │   冷却秒 [5]  ☑回复时@  ☑引用          │ │ │
│ │                           │ │ ├────────────────────────────────────────┤ │ │
│ │                           │ │ │ ☐ 上下文与限制                          │ │ │
│ │                           │ │ │   上下文长度[40] Token预算[1200]        │ │ │
│ │                           │ │ │   最大条数[2] 单条字数[120]             │ │ │
│ │                           │ │ ├────────────────────────────────────────┤ │ │
│ │                           │ │ │ ☐ 联网搜索   ☐ 互动开关                 │ │ │
│ │                           │ │ └────────────────────────────────────────┘ │ │
│ │                           │ │ [保存本作用域] [全部恢复继承] [删除该作用域]│ │
│ │                           │ └────────────────────────────────────────────┘ │
│ │ [＋添加] [刷新群列表]     │                                                │
│ └───────────────────────────┘                                                │
│ 状态：3 个群、2 个私聊有自定义配置 · scopes.json 已保存                       │
└──────────────────────────────────────────────────────────────────────────────┘
```

### 交互规则

| 操作 | 行为 |
|---|---|
| 点左侧某项 | 右侧灌入该作用域的覆盖值；**未覆盖的字段显示全局值但置灰** |
| 勾上分组标题的复选框 | 该组所有控件 `state='normal'`，可编辑；此时若用户不改，保存时写入的仍是当前显示值（= 显式覆盖） |
| 取消分组复选框 | 该组所有控件 `state='disabled'`，显示全局值；保存时**从 `scopes.json` 删掉这一整组** |
| 「全部群（默认）」 | 只读展示全局配置，所有分组都置灰。提示「要改默认值请去『AI 配置』页」 |
| 保存 | 只写有覆盖的作用域，无覆盖的作用域自动从文件删除（避免垃圾） |
| 删除该作用域 | 从 `scopes.json` 移除整个键，回到全继承 |
| 切换左侧项且有未保存改动 | `messagebox.askyesnocancel` 询问 |

### 灰显的两种语义要区分清楚

这是最容易做错的地方——**「灰」有两种含义**：

1. **禁用（不可编辑）**：分组未勾选 → 用 `state='disabled'`
2. **继承值展示**：控件里显示的是全局值 → 用**灰色前景**（`foreground='#888888'`）区分

不要只用一个「灰」表达两件事，否则用户分不清「这是继承来的」还是「这是不能改的」。建议：未勾选时 `disabled` + 文字前加 `继承：` 前缀。

### 私聊页要隐藏的项

按现有实现语义（`interactions.handle()` 开头 `if not group_id: return False`），以下和群强绑定，**私聊作用域下应隐藏**：

- `requests`（自动同意好友/加群）——私聊没有群号，语义不成立
- `song` 点歌 —— 现在只处理群消息
- `video` 视频推荐 —— 同上

保留：`ai`、`systemPrompt`、触发方式（私聊有 `privateReplyEnabled` / `privateAlwaysReply`）、上下文、搜索、`affinity`、`poke`（私聊拍一拍目前引擎侧直接 return，可先隐藏）。

> ⚠ 这里需要你拍板：**要不要让私聊也支持点歌/视频**？如果要，`interactions.handle()` 的前置判断和 `_send_group` 的调用链都要改，工作量会上去。

---

## 四、控件状态批量控制

```python
class InheritGroup(ttk.LabelFrame):
    """带「继承全局」勾选框的配置分组。"""

    def __init__(self, parent, title, on_toggle=None):
        super().__init__(parent, text=title)
        self.var = tk.BooleanVar(value=False)
        self.chk = ttk.Checkbutton(self, text='覆盖全局', variable=self.var,
                                   command=self._toggle)
        self.chk.grid(row=0, column=0, columnspan=4, sticky='w')
        self._body = ttk.Frame(self)
        self._body.grid(row=1, column=0, columnspan=4, sticky='we')
        self._on_toggle = on_toggle

    def _toggle(self):
        state = 'normal' if self.var.get() else 'disabled'
        for w in self._walk(self._body):
            try:
                w.configure(state=state)
            except tk.TclError:
                pass                        # Frame/Label 不支持 state，跳过
        if self._on_toggle:
            self._on_toggle(self.var.get())

    @staticmethod
    def _walk(widget):
        yield widget
        for c in widget.winfo_children():
            yield from InheritGroup._walk(c)

    def set_enabled(self, on: bool):
        self.var.set(on)
        self._toggle()
```

**注意**：`ttk.Frame` / `ttk.Label` 没有 `state` 选项，`configure(state=...)` 会抛 `TclError`，必须 try/except（上面已处理）。`ttk.Entry` / `ttk.Combobox` / `ttk.Checkbutton` / `tk.Text` 有 state，但 `tk.Text` 用 `'normal'/'disabled'` 而非 `ttk` 的，兼容。

---

## 五、与 `App` 的接线

```python
class ScopesTab(PageTab):
    def __init__(self, notebook, controller):
        super().__init__(notebook, padding=6)
        notebook.add(self, text=' 群/私聊 ')
        self.ctl = controller
        self.store = controller.scopes        # ScopeStore
        self._build()

    def load(self, cfg):
        # scopes 不属于 AppConfig，从 store 读；这里只刷新全局值用于灰显
        self._global = cfg
        self._refresh_list()

    def gather(self, cfg):
        # 覆盖配置独立于 config.json，不写回 AppConfig
        self.store.save()
```

**关键：`ScopesTab.gather()` 不写 `config.json`**。这是「存储用独立 `scopes.json`」这个决定带来的最大好处——你在 push 时清空 `config.json`，群配置不受影响。

---

## 六、GUI 重构的收益量化

| 项 | 现状 | 改造后 |
|---|---|---|
| `gui.py` 行数 | 1172 行单类 | 每页 100-200 行 × 6 |
| 新增一页的改动面 | 改 `App.__init__` + `_load_config` + `_gather`（3 处，共 260 行区域） | 新写一个类 + 列表里加一行 |
| `_gather` 漏赋值风险 | 高（130 行手写，漏一个字段就是静默 bug） | 低（每页只负责自己的字段） |
| `_editing_fw` 失同步 bug | 存在 | 消除 |

---

## 七、建议的实现顺序

1. **先抽 `PageTab` + 把现有 5 页搬过去**，不新增功能，只重构。验收标准：UI 与改造前**逐像素一致**，`config.json` 内容不变。
2. 抽 `EndpointEditor`，修 `_editing_fw` bug。
3. `ScopeStore` 完成并测过之后，再加 `ScopesTab`。
4. 最后做「从已连接群列表一键添加」这类便利功能。

**不要**把重构和新功能混在一步里——GUI 重构如果同时改行为，出问题时无法判断是重构引入的还是新功能引入的。
