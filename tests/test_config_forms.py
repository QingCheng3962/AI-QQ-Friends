import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from aafm_qq.config import AppConfig
from aafm_qq import config_forms as cf

cfg = AppConfig()
cfg.ai.model = "m1"; cfg.ai.cooldownSeconds = 0; cfg.ai.atReply = False
cfg.ai.blacklist = [{"id":"123","name":""},{"id":"456","name":""}]
cfg.ai.blockedWords = ["bad","worse"]
form = cf.read_form(cfg)
print("read model=%r cooldown=%r atReply=%r" % (form["ai.model"], form["ai.cooldownSeconds"], form["ai.atReply"]))
print("blacklist field:", repr(form["ai.blacklist"]))
print("blocked field:", repr(form["ai.blockedWords"]))

cfg2 = AppConfig()
cf.apply_form(cfg2, form)
print("roundtrip model=%r cooldown=%r atReply=%r bl=%r bw=%r" % (
  cfg2.ai.model, cfg2.ai.cooldownSeconds, cfg2.ai.atReply, cfg2.ai.blacklist, cfg2.ai.blockedWords))

# 数值类型：控件给字符串
form2 = dict(form); form2["ai.maxTokens"] = "2048"; form2["ai.temperature"] = "0.55"
cfg3 = AppConfig(); cf.apply_form(cfg3, form2)
print("types: maxTokens=%r(%s) temperature=%r(%s)" % (cfg3.ai.maxTokens, type(cfg3.ai.maxTokens).__name__, cfg3.ai.temperature, type(cfg3.ai.temperature).__name__))

print("specs:", len(cf.FIELD_SPECS), "fields")
print("endpoint roundtrip:")
cf.apply_endpoint(cfg3, "napcat", {"mode":"reverse","url":"ws://1.2.3.4:3001","listenPort":"9999","launcherPath":" C:/x "})
print("  ", cf.read_endpoint(cfg3, "napcat"))
print("split_list:", cf.split_list("123, 456；789 000"))
