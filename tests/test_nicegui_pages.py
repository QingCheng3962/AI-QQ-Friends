"""逐页构建测试：确认每个页面单独 build 都不抛异常，且能正确 gather。

测试全程使用临时目录，不会读写用户真实的 config.json / scopes.json。
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILS = []


def check(name, cond, detail=''):
    print('  %s %-50s %s' % ('OK  ' if cond else 'FAIL', name, detail))
    if not cond:
        FAILS.append(name)


def main() -> int:
    from nicegui import Client

    from aafm_qq import nicegui_app as ng
    from aafm_qq import scopes as scopes_mod
    from aafm_qq.config import AppConfig

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    # 测试绝不能写用户的真实数据文件：把 config.json / scopes.json 都指到临时目录。
    tmp = tempfile.mkdtemp()
    real_cfg = os.path.join(root, 'config.json')
    backup = None
    if os.path.exists(real_cfg):
        with open(real_cfg, 'rb') as f:
            backup = f.read()
    # 让 ScopeStore 默认路径指向临时文件
    scopes_mod.SCOPES_FILE = os.path.join(tmp, 'scopes.json')

    state = ng.get_state()
    # AppState 在 import 时已按真实路径建过 store，这里换成临时的
    state.scopes = scopes_mod.ScopeStore(scopes_mod.SCOPES_FILE)
    # gather 只改内存；万一某处触发 save()，也写到临时目录而不是真实 config.json
    tmp_cfg_path = os.path.join(tmp, 'config.json')
    state.ctl.config.save = lambda path=None: AppConfig.save(
        state.ctl.config, path or tmp_cfg_path)
    try:
        state.ctl.attach_scopes(state.scopes)
    except Exception:  # noqa: BLE001
        pass

    try:
        client = Client(page='/')
        with client:
            pages = {name: cls(state) for name, _i, cls in ng.PAGE_DEFS}
            check('7 个页面对象', len(pages) == 7, str(len(pages)))

            for name, cls in _iter_pages(ng):
                holder = ng.ui.column()
                with holder:
                    try:
                        pages[name].build()
                        check('%s.build()' % name, True)
                    except Exception as e:  # noqa: BLE001
                        import traceback
                        traceback.print_exc()
                        check('%s.build()' % name, False, str(e))

            # gather 往返：配置字段不丢
            cfg: AppConfig = state.ctl.config
            before = cfg.to_dict()
            for name, _cls in _iter_pages(ng):
                try:
                    pages[name].gather()
                except Exception as e:  # noqa: BLE001
                    check('%s.gather()' % name, False, str(e))
            after = cfg.to_dict()
            check('gather 后字段集合不变', set(before) == set(after))

            # ScopePage：添加群 + 覆盖字段 + 保存
            sp = pages['群/私聊']
            sp.t_new.value = '555666'
            sp._add_scope()
            check('作用域添加群', sp._sid == '555666', str(sp._sid))
            sp._sw['ai'].value = True
            sp._toggle('ai')
            sp._sect_w['ai']['model'].value = 'pgroup-model'
            sp._save_scope()
            eff = state.scopes.effective_ai(cfg.ai, 'group', '555666')
            check('覆盖生效', eff.model == 'pgroup-model', eff.model)
            check('其它群继承全局',
                  state.scopes.effective_ai(cfg.ai, 'group', '1') is cfg.ai)
            sp._reset_scope()
            check('恢复继承后无覆盖',
                  state.scopes.effective_ai(cfg.ai, 'group', '555666') is cfg.ai)

            # 私聊隐藏分组
            sp.sel_kind.value = '私聊'
            sp._switch_kind()
            sp.t_new.value = '10001'
            sp._add_scope()
            sp._render('10001')
            hidden_ok = all(not sp._sw[s].value for s in ng.PRIVATE_HIDDEN)
            check('私聊隐藏 requests/song/misc', hidden_ok)

            # 控件类型必须按 dataclass 真实类型判定，不能靠字段名前缀猜
            # （回归：searchKeywords 曾因以 search 开头被当成 bool，存成 "True"）
            from nicegui import ui as _ui
            bool_ok = True
            for section, widgets in sp._sect_w.items():
                for fname, w in widgets.items():
                    want_bool = ng._is_bool_field(section, fname)
                    is_bool = isinstance(w, _ui.switch)
                    if want_bool != is_bool:
                        bool_ok = False
                        print('      类型不符: %s.%s want_bool=%s got_switch=%s'
                              % (section, fname, want_bool, is_bool))
            check('覆盖页控件类型与字段类型一致', bool_ok)
    finally:
        if backup is not None:
            with open(real_cfg, 'wb') as f:
                f.write(backup)

    print()
    if FAILS:
        print('FAILED %d: %s' % (len(FAILS), FAILS))
        return 1
    print('全部通过')
    return 0


def _iter_pages(ng):
    return [(n, c) for n, _i, c in ng.PAGE_DEFS]


if __name__ == '__main__':
    raise SystemExit(main())
