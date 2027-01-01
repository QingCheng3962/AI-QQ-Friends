"""回归测试：AiBot 重构后行为是否与预期一致，以及分支 bug 是否已修。"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aafm_qq.ai_bot import AiBot
from aafm_qq.config import AiConfig
from aafm_qq.scopes import ScopeStore

FAILS = []


def check(name, got, want):
    ok = got == want
    print('  %s %-58s got=%r want=%r' % ('OK  ' if ok else 'FAIL', name, got, want))
    if not ok:
        FAILS.append(name)


def make(**over):
    """真实的 AiConfig 实例（生产环境里 AiBot.config 就是它）。"""
    cfg = AiConfig()
    cfg.baseUrl = 'http://x/v1'
    cfg.apiKey = 'k'
    cfg.model = 'global-model'
    cfg.systemPrompt = 'GLOBAL PROMPT'
    cfg.privateAlwaysReply = True
    cfg.triggerEnabled = True
    cfg.triggerWord = '[AI]'
    cfg.triggerRegex = ''
    cfg.maxCharsPerMessage = 6
    cfg.cooldownSeconds = 0
    for k, v in over.items():
        setattr(cfg, k, v)
    return cfg


def bot(scopes=None, **over):
    return AiBot(make(**over), lambda *a: True, lambda *a: None, scopes=scopes)


print('=== A. 分支 bug 已修：私聊不受群规则影响 ===')
b = bot(triggerRegex='天气')
check('私聊含「天气」不再被群正则触发',
      b._should_reply({'isPrivate': True, 'content': '今天天气咋样', 'userId': '1'}),
      True)   # privateAlwaysReply=True -> 每条都回，这是应该的
b2 = bot(triggerRegex='天气', privateAlwaysReply=False)
check('私聊每条都回=关 + 无触发词 -> False',
      b2._should_reply({'isPrivate': True, 'content': '今天天气咋样', 'userId': '1'}),
      False)  # 不再掉进群 triggerRegex 分支

print('=== B. 群聊触发方式仍然完好 ===')
b3 = bot()
check('群聊 [AI] 开头触发', b3._should_reply(
    {'isPrivate': False, 'content': '[AI]你好'}), True)
check('群聊 [AI] 不在开头不触发', b3._should_reply(
    {'isPrivate': False, 'content': '你好[AI]'}), False)
check('群聊 triggerRegex 任意位置仍生效', bot(triggerRegex='天气')._should_reply(
    {'isPrivate': False, 'content': '今天天气'}), True)
check('群聊 被@ + mentionReply', bot(mentionReply=True)._should_reply(
    {'isPrivate': False, 'mentioned': True, 'content': 'hi'}), True)

print('=== C. 无 scopes 时行为不变 ===')
check('_effective 返回全局对象本身', b3._effective({'groupId': '1'}) is b3.config, True)

print('=== D. 有 scopes 时按群覆盖 ===')
d = tempfile.mkdtemp()
store = ScopeStore(os.path.join(d, 'scopes.json'))
store.set_field('group', '111', 'ai', 'model', 'group-model')
store.set_field('group', '111', 'ai', 'systemPrompt', 'GROUP PROMPT')
store.set_field('group', '111', 'ai', 'cooldownSeconds', 0)
bs = bot(scopes=store)
eff111 = bs._effective({'groupId': '111'})
eff222 = bs._effective({'groupId': '222'})
check('群111 model 被覆盖', eff111.model, 'group-model')
check('群111 提示词被覆盖', eff111.systemPrompt, 'GROUP PROMPT')
check('群111 冷却显式0', eff111.cooldownSeconds, 0)
check('群222 继承全局 model', eff222.model, 'global-model')
check('群222 就是全局对象', eff222 is bs.config, True)

print('=== E. 私聊作用域独立于群作用域 ===')
store.set_field('private', '900', 'ai', 'model', 'pm-model')
check('私聊900 model', bs._effective({'isPrivate': True, 'userId': '900'}).model, 'pm-model')
check('群111 不受私聊影响', bs._effective({'groupId': '111'}).model, 'group-model')

print('=== F. 单条字数按群覆盖生效 ===')
bg = bot(scopes=store)
store.set_field('group', '333', 'ai', 'maxCharsPerMessage', 3)
eff333 = bg._effective({'groupId': '333'})
check('群333 单条字数=3', eff333.maxCharsPerMessage, 3)
check('_split_reply 用该群配置', bg._split_reply('abcdefghi', eff333), ['abc', 'def'])
check('全局单条字数仍=6', bg._split_reply('abcdefghi', bg.config), ['abcdef', 'ghi'])

print('=== G. 引号对称裁剪 ===')
check('_clean 对称去引号', bs._clean('“你好”'), '你好')
check('_clean 保留内部引号', bs._clean('他说“你好”'), '他说“你好”')

print()
if FAILS:
    print('FAILED %d: %s' % (len(FAILS), FAILS))
    sys.exit(1)
print('全部通过')
