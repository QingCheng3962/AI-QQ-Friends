"""设计稿原型：per-scope 配置的 OMIT 哨兵与合并语义。

这不是最终实现，只是把 PER_SCOPE_CONFIG_PLAN.md 第二、四节的核心
语义写成可运行代码，用来验证「显式 False / 显式 0 / 未配置」三态
是否真的能被正确区分。跑法：python docs/scope_proto.py
"""
from dataclasses import dataclass, field, fields
from typing import Any, Dict, List, Optional


# ---------------------------------------------------------------- OMIT
class _OmitType:
    """「用户没填」的唯一表示。

    不能用 None：None 是合法值（清空 apiKey 之类）。
    不能用 False/0：那会把「用户显式关闭」误判成「未配置」。
    """
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return 'OMIT'

    def __bool__(self) -> bool:
        # 故意抛错：任何 `if field_value:` 的写法都是 bug，要在开发期就炸出来，
        # 而不是在线上悄悄把显式 False 当成未配置。
        raise TypeError('OMIT 不能参与真值判断；请用 `is OMIT` 比较')


OMIT = _OmitType()


# ------------------------------------------------------- 演示用配置类
@dataclass
class DemoAiConfig:
    enabled: bool = True
    provider: str = 'openai'
    model: str = 'gpt-4o-mini'
    temperature: float = 0.8
    triggerWord: str = '[AI]'
    cooldownSeconds: int = 5
    atReply: bool = True
    systemPrompt: str = '全局人设'
    blacklist: List[Dict[str, str]] = field(default_factory=list)

    def validate(self) -> None:
        self.temperature = max(0.0, min(2.0, float(self.temperature)))
        self.cooldownSeconds = max(0, int(self.cooldownSeconds))
        self.atReply = bool(self.atReply)
        self.enabled = bool(self.enabled)


def merge(base, override: Dict[str, Any], cls):
    """把 override 里出现过的字段盖到 base 上，其余继承。

    关键：只有 **键存在** 才算覆盖。override 里没有的键 → 用 base 的值。
    """
    known = {f.name for f in fields(cls)}
    unknown = set(override) - known
    if unknown:                         # 手改 scopes.json 写错字段名时别静默吞掉
        raise KeyError('未知字段: %s' % ', '.join(sorted(unknown)))
    kwargs = {}
    for f in fields(cls):
        v = override.get(f.name, OMIT)
        kwargs[f.name] = getattr(base, f.name) if v is OMIT else v
    out = cls(**kwargs)
    out.validate()
    return out


# ------------------------------------------------------------ 自测
def main() -> int:
    fails = []

    def check(name, got, want):
        ok = got == want
        print('  %s %-52s got=%r want=%r' % ('OK  ' if ok else 'FAIL', name, got, want))
        if not ok:
            fails.append(name)

    base = DemoAiConfig()

    print('== 1. 未覆盖任何字段 → 全部继承 ==')
    m = merge(base, {}, DemoAiConfig)
    check('model 继承', m.model, 'gpt-4o-mini')
    check('cooldown 继承', m.cooldownSeconds, 5)

    print('== 2. 只覆盖 model，其它不动 ==')
    m = merge(base, {'model': 'deepseek-chat'}, DemoAiConfig)
    check('model 被覆盖', m.model, 'deepseek-chat')
    check('provider 仍继承', m.provider, 'openai')
    check('systemPrompt 仍继承', m.systemPrompt, '全局人设')

    print('== 3. 显式关闭 —— 这是三态设计的核心用例 ==')
    m = merge(base, {'cooldownSeconds': 0, 'atReply': False}, DemoAiConfig)
    check('cooldown 显式为 0', m.cooldownSeconds, 0)
    check('atReply 显式为 False', m.atReply, False)

    print('== 4. 反例：`if v:` 朴素写法确实会把显式值吞掉（断言它"是错的"）==')
    # 这一组是**故意演示错误的实现**，所以断言的是「朴素写法 ≠ 期望值」。
    naive = {}
    for k, raw in (('cooldownSeconds', 0), ('atReply', False)):
        naive[k] = raw if raw else getattr(base, k)   # 朴素（有 bug）的写法
    naive_cool = naive['cooldownSeconds']
    naive_at = naive['atReply']
    check('朴素写法把 cooldown=0 吞成 5（证明朴素写法不可用）', naive_cool, 5)
    check('朴素写法把 atReply=False 吞成 True（证明朴素写法不可用）', naive_at, True)
    # 而 OMIT 版本（第 3 组）保留了显式值 —— 对比即说明三态的必要性
    check('三态版本保留了显式 0', merge(base, {'cooldownSeconds': 0}, DemoAiConfig).cooldownSeconds, 0)
    check('三态版本保留了显式 False', merge(base, {'atReply': False}, DemoAiConfig).atReply, False)

    print('== 5. base 不被修改（merge 必须无副作用）==')
    before = base.cooldownSeconds, base.atReply
    merge(base, {'cooldownSeconds': 99}, DemoAiConfig)
    check('base.cooldownSeconds 未变', base.cooldownSeconds, before[0])
    check('base.atReply 未变', base.atReply, before[1])

    print('== 6. 字段名写错要报错，不能静默 ==')
    try:
        merge(base, {'modle': 'typo'}, DemoAiConfig)
        check('未知字段应抛 KeyError', 'no-raise', 'KeyError')
    except KeyError as e:
        check('未知字段抛 KeyError', 'KeyError', 'KeyError')
        print('     ->', e)

    print('== 7. OMIT 参与真值判断必须炸 ==')
    try:
        bool(OMIT)
        check('bool(OMIT) 应抛 TypeError', 'no-raise', 'TypeError')
    except TypeError:
        check('bool(OMIT) 抛 TypeError', 'TypeError', 'TypeError')

    print('== 8. 合并后再次 validate（温度越界被钳位）==')
    m = merge(base, {'temperature': 9.9}, DemoAiConfig)
    check('温度被钳到 2.0', m.temperature, 2.0)

    print()
    if fails:
        print('FAILED:', fails)
        return 1
    print('全部通过：三态语义成立，merge 无副作用，typo 会被发现。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
