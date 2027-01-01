"""直接以「只起服务、不开浏览器」的方式运行界面（服务器 / 远程部署用）。

用法::

    python run_web.py                # 端口 8610
    python run_web.py --port 8080
    python run_web.py --host 0.0.0.0 # 允许局域网访问
    python run_web.py --host 0.0.0.0 --auto-connect   # 启动后自动连接 QQ 网关

与 ``python main.py --no-browser`` 的区别：这会把服务监听在指定
接口上，适合放在服务器里用浏览器远程访问。
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from aafm_qq.nicegui_app import patch_nicegui_process_pool, ui


def main() -> None:
    parser = argparse.ArgumentParser(description='AI QQ Friends (Web 界面)')
    parser.add_argument('--port', type=int, default=8610)
    parser.add_argument('--host', default='127.0.0.1',
                        help='监听地址；0.0.0.0 表示允许局域网访问')
    parser.add_argument('--reload', action='store_true', help='开发用热重载')
    parser.add_argument('--auto-connect', action='store_true',
                        help='启动后自动连接 QQ 网关（无人值守部署用）')
    args = parser.parse_args()

    from aafm_qq import nicegui_app
    nicegui_app.patch_nicegui_process_pool()
    if args.auto_connect:
        import threading
        import time

        def _auto_connect() -> None:
            time.sleep(1.5)
            try:
                nicegui_app.get_state().ctl.start_qq()
                print('[aiqq] 已自动连接 QQ 网关。', flush=True)
            except Exception as e:  # noqa: BLE001
                print('[aiqq] 自动连接失败: %s' % e, flush=True)

        threading.Thread(target=_auto_connect, daemon=True,
                         name='aiqq-autoconnect').start()
    ui.run(host=args.host, port=args.port, show=False,
           reload=args.reload, title='AI QQ Friends', dark=True, favicon='🤖')


if __name__ == '__main__':
    main()
