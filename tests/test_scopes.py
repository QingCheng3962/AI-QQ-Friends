import sys, os, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from aafm_qq.scopes import ScopeStore, OMIT, merge
from aafm_qq.config import AiConfig, SongConfig

d = tempfile.mkdtemp(); p = os.path.join(d, "scopes.json")
logs = []
s = ScopeStore(p, on_log=lambda l,m: logs.append((l,m)))
base = AiConfig()
base.validate()

print("1) 无覆盖 -> 返回 base 本体（零拷贝）")
print("   ", s.effective_ai(base, "group", "1") is base)

print("2) 覆盖 model，其它继承")
s.set_field("group", "1", "ai", "model", "deepseek-chat")
eff = s.effective_ai(base, "group", "1")
print("    model =", eff.model, "| provider =", eff.provider, "| is base:", eff is base)

print("3) 显式 0 / False 保留")
s.set_field("group", "1", "ai", "cooldownSeconds", 0)
s.set_field("group", "1", "ai", "atReply", False)
eff = s.effective_ai(base, "group", "1")
print("    cooldown =", eff.cooldownSeconds, "| atReply =", eff.atReply)

print("4) 全局 base 未被污染")
print("    base.cooldown =", base.cooldownSeconds, "| base.model =", base.model)

print("5) 存盘 + 重新载入后语义不变")
s.set_name("group", "1", "测试群")
s.save()
s2 = ScopeStore(p)
e2 = s2.effective_ai(base, "group", "1")
print("    model =", e2.model, "cooldown =", e2.cooldownSeconds, "atReply =", e2.atReply, "name =", s2.name_of("group","1"))
print("    file:", open(p, encoding="utf-8").read().replace("\n"," ")[:160])

print("6) clear_field 回到继承")
s2.clear_field("group", "1", "ai", "cooldownSeconds")
print("    cooldown now =", s2.effective_ai(base, "group", "1").cooldownSeconds,
      "| is base:", s2.effective_ai(base, "group", "1") is base)

print("7) 私聊独立")
s2.set_field("private", "10001", "ai", "privateAlwaysReply", False)
print("    private10001 privateAlwaysReply =", s2.effective_ai(base, "private", "10001").privateAlwaysReply)
print("    group1 unaffected =", s2.effective_ai(base, "group", "1").privateAlwaysReply)

print("8) 坏 JSON 不阻断启动")
open(p,"w",encoding="utf-8").write("{ broken")
s3 = ScopeStore(p, on_log=lambda l,m: logs.append((l,m)))
print("    loaded ok, scopes =", s3.list_scopes(), "| log:", logs[-1] if logs else None)

print("9) 原子写 tmp 残留检查")
import glob
print("    leftovers:", glob.glob(p+"*"))
print("ALL OK")
