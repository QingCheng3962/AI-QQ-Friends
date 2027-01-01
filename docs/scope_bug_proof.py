"""验证：_should_reply 的分支顺序 bug 会被 per-scope 覆盖放大多少。

跑法：python docs/scope_bug_proof.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aafm_qq.ai_bot import AiBot  # noqa: E402


def make(**over):
    class C:
        enabled = True
        provider = 'openai'
        baseUrl = 'http://x/v1'
        apiKey = 'k'
        model = 'm'
        temperature = 0.7
        maxTokens = 100
        timeoutSeconds = 30
        retryCount = 1
        systemPrompt = 'sys'
        mentionReply = False
        triggerEnabled = True
        triggerWord = '[AI]'
        triggerRegex = ''
        autoReply = False
        autoReplyChance = 0
        atReply = True
        quoteReply = True
        privateReplyEnabled = True
        privateAlwaysReply = True
        stripTrigger = True
        blockedWords = []
        contextEnabled = True
        contextLength = 10
        contextTokenBudget = 100
        maxReplyMessages = 2
        maxCharsPerMessage = 100
        cooldownSeconds = 0
        blacklist = []

    for k, v in over.items():
        setattr(C, k, v)
    return C


def bot(**over):
    return AiBot(make(**over), lambda *a: True, lambda *a: None)


def main() -> int:
    print('=== 现状 bug：triggerRegex 对私聊生效，且是任意位置匹配 ===')
    print('场景：群 A 配了触发正则「天气」（想"只在这个群对天气问题敏感"）')
    print('     用户在私聊里说「今天天气咋样」——本不该触发，私聊走的是 private 规则')
    b = bot(triggerRegex='天气')
    print('  私聊 should_reply =', b._should_reply(
        {'isPrivate': True, 'content': '今天天气咋样', 'userId': '10001'}))
    print('  ↑ True 就是 bug：群配置的行业正则泄漏到了私聊')

    print()
    print('=== 同一个 bug 在「群级不同 regex」下会放大 ===')
    print('场景：群 A 用 [AI]，群 B 用 [bot]，群 C 用 regex「(公告|通知)」')
    scopes = [
        ('群A', {'triggerWord': '[AI]'}),
        ('群B', {'triggerWord': '[bot]'}),
        ('群C', {'triggerRegex': '(公告|通知)'}),
    ]
    print('  期望：每个群只认自己的触发方式，私聊不受任何群 regex 影响')
    for name, ov in scopes:
        b = bot(**ov)
        leaked = b._should_reply(
            {'isPrivate': True, 'content': '这是通知：明天停服', 'userId': '10001'})
        print('  %s 的配置泄漏到私聊？%s' % (name, leaked))

    print()
    print('=== 另外两处语义问题 ===')
    b = bot(privateAlwaysReply=False, triggerWord='[AI]')
    print('  私聊每条都回=关，私聊消息没有 [AI] ->', b._should_reply(
        {'isPrivate': True, 'content': '在吗', 'userId': '10001'}),
        '（期望 False；实际掉进了群触发词判断）')
    b2 = bot(mentionReply=True, privateReplyEnabled=False)
    print('  私聊也回复=关，私聊里 @ 了机器人 ->', b2._should_reply(
        {'isPrivate': True, 'mentioned': True, 'content': 'hi', 'userId': '10001'}),
        '（期望 False，这里恰好对）')

    print()
    print('结论：per-scope 之前必须先修 _should_reply，')
    print('      否则每个群的 customize 都会以不可预期的方式互相污染。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
