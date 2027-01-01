"""AI QQ Friends entry point.

默认启动 NiceGUI 版界面（``aafm_qq/nicegui_app.py``）：它在本地起一个 Web
服务并自动打开浏览器，因此不需要额外下载任何 GUI 运行时（Flet 的桌面模式
需要 ``flet-web`` 前端资源，网络受限时容易装不全）。

其他界面仍可选用::

    python main.py --tk          # 旧的 tkinter 界面
    python main.py --flet        # Flet 界面（需 flet[all]）
    python main.py --port 8080   # 指定 NiceGUI 端口（默认 8610）
    python main.py --no-browser  # 不自动打开浏览器
    python main.py --no-browser --auto-connect  # 启动后自动连接 QQ 网关
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _run_tk() -> None:
    from aafm_qq.gui import run
    run()


def _run_flet() -> None:
    from aafm_qq.flet_app import run
    run()


def _run_nicegui(port: int, show: bool, auto_connect: bool = False) -> None:
    from aafm_qq.nicegui_app import run
    run(port=port, show=show, auto_connect=auto_connect)


def main() -> None:
    args = sys.argv[1:]

    if '--tk' in args:
        _run_tk()
        return
    if '--flet' in args:
        _run_flet()
        return

    port = 8610
    if '--port' in args:
        try:
            port = int(args[args.index('--port') + 1])
        except (IndexError, ValueError):
            print('[aiqq] --port 后面需要一个端口号，使用默认 8610')
    show = '--no-browser' not in args
    auto_connect = '--auto-connect' in args
    try:
        _run_nicegui(port, show, auto_connect)
    except ImportError as e:
        print('[aiqq] NiceGUI 不可用（%s），回退到 tkinter 界面。' % e)
        _run_tk()


if __name__ == '__main__':
    main()
