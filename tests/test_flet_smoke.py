"""Flet 界面（备选）的轻量检查。

Flet 现在是可选界面（``python main.py --flet``）。这里只验证模块可导入、
关键入口存在，**不**构建页面——完整构建需要 Flet 桌面运行时，在无 GUI /
受限沙箱环境里不可靠，而且会触碰用户的配置文件。

NiceGUI 才是默认界面的正式测试，见 test_nicegui_pages.py / test_nicegui_http.py。
"""
import importlib.util
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILS = []


def check(name, cond, detail=''):
    print('  %s %-50s %s' % ('OK  ' if cond else 'FAIL', name, detail))
    if not cond:
        FAILS.append(name)


def main() -> int:
    has_flet = importlib.util.find_spec('flet') is not None
    check('flet 是否安装', True, '已安装' if has_flet else '未安装（备选界面，可跳过）')

    if not has_flet:
        print('\n  flet 未安装，跳过（不影响默认 NiceGUI 界面）。')
        return 0

    import aafm_qq.flet_app as fa
    check('flet_app 可导入', True)
    check('run 入口存在', callable(getattr(fa, 'run', None)))
    for cls in ('App', 'ConnectPage', 'AiPage', 'InteractPage', 'MiscPage',
                'ScopePage', 'LogPage'):
        check('包含 %s' % cls, hasattr(fa, cls))

    # 页面定义表应覆盖全部页面（不构建，只看结构）
    defs = getattr(fa.App, 'PAGES', None)
    check('App.PAGES 有 6 项', isinstance(defs, list) and len(defs) == 6,
          str(len(defs)) if defs else 'None')

    print()
    if FAILS:
        print('FAILED:', FAILS)
        return 1
    print('通过')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
