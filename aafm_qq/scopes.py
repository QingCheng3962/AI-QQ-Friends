"""Per-scope (单群 / 单私聊) 配置覆盖。

设计要点见 ``docs/PER_SCOPE_CONFIG_PLAN.md``，这里实现其中最关键的三个语义：

1. **三态**：字段「未配置」用 :data:`OMIT` 表示，而不是 ``None`` / ``False`` / ``0``。
   这样才能区分「用户显式关掉冷却（0）」和「用户没填（用全局 5）」。
2. **无覆盖零拷贝**：绝大多数群没有覆盖配置，``effective_*`` 直接返回全局对象，
   不构造新的 dataclass，避免每条消息都做一次合并。
3. **独立存储**：写 ``scopes.json``，与 ``config.json`` 解耦。清空 ``config.json``
   不会丢群配置。

线程模型：``AiBot`` 工作线程、``Controller`` 事件线程、GUI 主线程都会读，
统一用 ``RLock`` 保护。``effective_*`` 返回的是**新对象或全局对象**，调用方
不得原地修改（全局对象是共享的）。
"""
from __future__ import annotations

import copy
import json
import os
import threading
import traceback
from dataclasses import fields
from typing import Any, Dict, List, Optional, Tuple

from .config import (AffinityConfig, AiConfig, BASE_DIR, MiscConfig, PokeConfig,
                     RequestConfig, SongConfig)

SCOPES_FILE = os.path.join(BASE_DIR, 'scopes.json')

GROUP = 'group'
PRIVATE = 'private'

#: 每个作用域下允许的配置段 -> 对应的 dataclass
SECTIONS = {
    'ai': AiConfig,
    'song': SongConfig,
    'affinity': AffinityConfig,
    'poke': PokeConfig,
    'requests': RequestConfig,
    'misc': MiscConfig,
}

#: 私聊作用域下无意义的段（没有群号，语义不成立）
PRIVATE_HIDDEN_SECTIONS = ('requests',)


class _OmitType:
    """「用户未配置该字段」的唯一哨兵。

    故意**不能**参与真值判断：任何 ``if value:`` 的写法都会在开发期抛
    :class:`TypeError`，而不是悄悄把显式的 ``False`` / ``0`` 当成未配置。
    """
    _instance: Optional['_OmitType'] = None

    def __new__(cls) -> '_OmitType':
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return 'OMIT'

    def __bool__(self) -> bool:
        raise TypeError('OMIT 不能参与真值判断，请用 `is OMIT` 比较')

    def __copy__(self) -> '_OmitType':
        return self

    def __deepcopy__(self, memo: Any) -> '_OmitType':
        return self


OMIT = _OmitType()


def merge(base: Any, override: Dict[str, Any], cls: Any) -> Any:
    """把 ``override`` 里**出现过**的字段盖到 ``base`` 上，其余继承。

    只按「键是否存在」判断是否覆盖 —— 这正是三态语义的落点。

    :raises KeyError: ``override`` 里有 ``cls`` 不认识的字段名（手改 JSON 打错字
        时应当立刻报错，而不是静默忽略）。
    """
    known = {f.name for f in fields(cls)}
    unknown = set(override) - known
    if unknown:
        raise KeyError('未知配置字段: %s' % ', '.join(sorted(unknown)))
    kwargs: Dict[str, Any] = {}
    for f in fields(cls):
        v = override.get(f.name, OMIT)
        kwargs[f.name] = copy.deepcopy(getattr(base, f.name)) if v is OMIT else v
    out = cls(**kwargs)
    out.validate()
    return out


def scope_key(kind: str, scope_id: str) -> Tuple[str, str]:
    return (str(kind), str(scope_id))


class ScopeStore:
    """``scopes.json`` 的读写 + 生效配置解析。

    文件结构::

        {
          "version": 1,
          "groups":   {"123456": {"name": "...", "ai": {...}, "song": {...}}},
          "privates": {"10001":  {"name": "...", "ai": {...}}}
        }
    """

    def __init__(self, path: str = SCOPES_FILE, on_log=None) -> None:
        self.path = path
        self._log = on_log or (lambda level, msg: None)
        self._lock = threading.RLock()
        # (kind, id) -> {section: {field: value}}
        self._data: Dict[Tuple[str, str], Dict[str, Dict[str, Any]]] = {}
        # (kind, id) -> 显示名（纯元数据，不参与合并）
        self._names: Dict[Tuple[str, str], str] = {}
        # 生效配置缓存：(kind, id, section) -> 合并结果
        self._cache: Dict[Tuple[str, str, str], Any] = {}
        # 已经报过「合并失败」的 (kind, id, section)，避免刷屏
        self._warned: set = set()
        self.load()

    # ------------------------------------------------------------------
    # 读写
    # ------------------------------------------------------------------
    def load(self) -> None:
        """读盘。任何异常都降级为空 store，绝不阻断程序启动。"""
        with self._lock:
            self._data.clear()
            self._names.clear()
            self._cache.clear()
            if not os.path.exists(self.path):
                return
            try:
                with open(self.path, 'r', encoding='utf-8') as f:
                    raw = json.load(f)
            except Exception as e:  # noqa: BLE001
                self._log('warn', 'scopes.json 读取失败（已忽略）: %s' % e)
                return
            if not isinstance(raw, dict):
                self._log('warn', 'scopes.json 结构不对（已忽略）')
                return
            for kind, bucket in ((GROUP, raw.get('groups')),
                                 (PRIVATE, raw.get('privates'))):
                if not isinstance(bucket, dict):
                    continue
                for sid, entry in bucket.items():
                    if not isinstance(entry, dict):
                        continue
                    key = scope_key(kind, str(sid))
                    name = str(entry.get('name') or '')
                    if name:
                        self._names[key] = name
                    sections: Dict[str, Dict[str, Any]] = {}
                    for sec, cls in SECTIONS.items():
                        val = entry.get(sec)
                        if not isinstance(val, dict):
                            continue
                        known = {f.name for f in fields(cls)}
                        clean = {k: v for k, v in val.items() if k in known}
                        dropped = set(val) - known
                        if dropped:
                            self._log('warn', 'scopes.json %s/%s 有未知字段已忽略: %s'
                                      % (sid, sec, ', '.join(sorted(dropped))))
                        if clean:
                            sections[sec] = clean
                    if sections:
                        self._data[key] = sections

    def save(self) -> None:
        """原子写盘：先写 .tmp 再 os.replace，避免写一半崩溃损坏文件。"""
        with self._lock:
            out: Dict[str, Any] = {'version': 1, 'groups': {}, 'privates': {}}
            for (kind, sid), sections in self._data.items():
                bucket = 'groups' if kind == GROUP else 'privates'
                entry: Dict[str, Any] = {}
                name = self._names.get((kind, sid))
                if name:
                    entry['name'] = name
                entry.update({sec: dict(vals) for sec, vals in sections.items()})
                out[bucket][sid] = entry
            tmp = self.path + '.tmp'
            try:
                with open(tmp, 'w', encoding='utf-8') as f:
                    json.dump(out, f, ensure_ascii=False, indent=2)
                os.replace(tmp, self.path)
            except Exception as e:  # noqa: BLE001
                self._log('error', 'scopes.json 保存失败: %s' % e)
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def has_scope(self, kind: str, scope_id: str) -> bool:
        with self._lock:
            return scope_key(kind, scope_id) in self._data

    def get(self, kind: str, scope_id: str) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._data.get(scope_key(kind, scope_id), {}))

    def get_fields(self, kind: str, scope_id: str, section: str) -> Dict[str, Any]:
        """某作用域某段里**被覆盖**的字段（未覆盖的字段不出现）。"""
        with self._lock:
            return dict(self._data.get(scope_key(kind, scope_id), {})
                        .get(section, {}))

    def name_of(self, kind: str, scope_id: str) -> str:
        with self._lock:
            return self._names.get(scope_key(kind, scope_id), '')

    def list_scopes(self, kind: Optional[str] = None) -> List[Tuple[str, str, str]]:
        """``[(kind, scope_id, name)]``，按作用域 id 排序。"""
        with self._lock:
            items = [(k, s, self._names.get((k, s), '')) for (k, s) in self._data]
        items.sort(key=lambda x: (x[0] != GROUP, x[1]))
        return [x for x in items if kind is None or x[0] == kind]

    # ------------------------------------------------------------------
    # 修改
    # ------------------------------------------------------------------
    def set_section(self, kind: str, scope_id: str, section: str,
                    values: Dict[str, Any], name: str = '') -> None:
        """整段替换（GUI「保存本作用域」用）。``values`` 为空则删掉该段。"""
        if section not in SECTIONS:
            raise KeyError('未知配置段: %s' % section)
        known = {f.name for f in fields(SECTIONS[section])}
        clean = {k: v for k, v in (values or {}).items() if k in known}
        key = scope_key(kind, scope_id)
        with self._lock:
            sections = self._data.setdefault(key, {})
            if clean:
                sections[section] = clean
            else:
                sections.pop(section, None)
            if name:
                self._names[key] = str(name)
            if not self._data.get(key):
                self._data.pop(key, None)
            self._cache.clear()

    def set_field(self, kind: str, scope_id: str, section: str,
                  field_name: str, value: Any) -> None:
        key = scope_key(kind, scope_id)
        with self._lock:
            self._data.setdefault(key, {}).setdefault(section, {})[field_name] = value
            self._cache.clear()

    def clear_field(self, kind: str, scope_id: str, section: str,
                    field_name: str) -> None:
        """让单个字段回到「继承全局」。"""
        key = scope_key(kind, scope_id)
        with self._lock:
            sections = self._data.get(key)
            if not sections:
                return
            sec = sections.get(section)
            if sec:
                sec.pop(field_name, None)
                if not sec:
                    sections.pop(section, None)
            if not sections:
                self._data.pop(key, None)
            self._cache.clear()

    def clear_section(self, kind: str, scope_id: str, section: str) -> None:
        key = scope_key(kind, scope_id)
        with self._lock:
            sections = self._data.get(key)
            if not sections:
                return
            sections.pop(section, None)
            if not sections:
                self._data.pop(key, None)
            self._cache.clear()

    def delete_scope(self, kind: str, scope_id: str) -> None:
        key = scope_key(kind, scope_id)
        with self._lock:
            self._data.pop(key, None)
            self._names.pop(key, None)
            self._cache.clear()

    def set_name(self, kind: str, scope_id: str, name: str) -> None:
        key = scope_key(kind, scope_id)
        with self._lock:
            if name:
                self._names[key] = str(name)
            else:
                self._names.pop(key, None)

    # ------------------------------------------------------------------
    # 生效配置解析
    # ------------------------------------------------------------------
    def effective(self, base: Any, kind: str, scope_id: str, section: str) -> Any:
        """返回某作用域在某段上的生效配置。

        **无覆盖时直接返回 ``base`` 本身**（零分配，绝大多数群走这条路径）。
        """
        if not scope_id:
            return base
        cls = SECTIONS[section]
        key = scope_key(kind, scope_id)
        ck = (key[0], key[1], section)
        with self._lock:
            hit = self._cache.get(ck)
            if hit is not None:
                return hit
            override = self._data.get(key, {}).get(section)
            if not override:
                return base                     # 不缓存 base：它会被 GUI 原地改
            try:
                out = merge(base, override, cls)
            except Exception as e:  # noqa: BLE001
                # 回退到全局值（不能让一个坏掉的作用域拖垮机器人），但**必须留下
                # 可诊断的痕迹**，且同一处只报一次，避免每条消息刷屏。
                msg = '作用域 %s/%s 的 %s 配置合并失败，已用全局值: %s: %s' % (
                    scope_id, kind, section, type(e).__name__, e)
                if ck not in self._warned:
                    self._warned.add(ck)
                    self._log('warn', msg)
                    self._log('warn', traceback.format_exc())
                return base
            self._cache[ck] = out
            return out

    def effective_ai(self, base: AiConfig, kind: str, scope_id: str) -> AiConfig:
        return self.effective(base, kind, scope_id, 'ai')

    def effective_song(self, base: SongConfig, kind: str, scope_id: str) -> SongConfig:
        return self.effective(base, kind, scope_id, 'song')

    def effective_affinity(self, base: AffinityConfig,
                           kind: str, scope_id: str) -> AffinityConfig:
        return self.effective(base, kind, scope_id, 'affinity')

    def effective_poke(self, base: PokeConfig, kind: str, scope_id: str) -> PokeConfig:
        return self.effective(base, kind, scope_id, 'poke')

    def effective_requests(self, base: RequestConfig,
                           kind: str, scope_id: str) -> RequestConfig:
        return self.effective(base, kind, scope_id, 'requests')

    def effective_misc(self, base: MiscConfig, kind: str, scope_id: str) -> MiscConfig:
        return self.effective(base, kind, scope_id, 'misc')

    def invalidate(self) -> None:
        """外部手改了配置文件后调用。"""
        with self._lock:
            self._cache.clear()
