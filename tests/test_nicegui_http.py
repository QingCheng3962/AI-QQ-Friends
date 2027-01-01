"""端到端 HTTP 测试：自己拉起一个临时 NiceGUI 服务并验证。

不依赖外部已启动的服务，也不读写用户真实的配置文件——服务在临时目录、
指定端口上启动，测完即关。
"""
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

FAILS = []
PORT = 8631


def check(name, cond, detail=''):
    print('  %s %-52s %s' % ('OK  ' if cond else 'FAIL', name, detail))
    if not cond:
        FAILS.append(name)


def wait_port(port, timeout=40.0):
    """等服务开始监听。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=1):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def get(path='/', timeout=10):
    try:
        with urllib.request.urlopen('http://127.0.0.1:%d%s' % (PORT, path),
                                    timeout=timeout) as r:
            return r.status, r.read().decode('utf-8', 'replace')
    except Exception as e:  # noqa: BLE001
        return None, repr(e)


def main() -> int:
    launcher = os.path.join(ROOT, '_tmp_web_app.py')
    with open(launcher, 'w', encoding='utf-8') as f:
        f.write(
            'import os, sys\n'
            'sys.path.insert(0, %r)\n'
            'from aafm_qq.nicegui_app import patch_nicegui_process_pool, ui\n'
            'patch_nicegui_process_pool()\n'
            'ui.run(host="127.0.0.1", port=%d, show=False, reload=False,\n'
            '       title="AI QQ Friends", dark=True)\n' % (ROOT, PORT))

    proc = None
    err_path = os.path.join(tempfile.mkdtemp(), 'stderr.txt')
    try:
        err_file = open(err_path, 'w', encoding='utf-8')
        proc = subprocess.Popen([sys.executable, launcher],
                                cwd=ROOT, stdout=subprocess.DEVNULL,
                                stderr=err_file)
        ok = wait_port(PORT)
        check('服务在端口 %d 上启动' % PORT, ok)
        if not ok:
            err_file.flush()
            with open(err_path, encoding='utf-8', errors='replace') as f:
                print('  stderr:', f.read()[-1500:])
            return 1

        print()
        print('=== 首页 ===')
        st, body = get('/')
        check('GET / 返回 200', st == 200, str(st))
        if st != 200:
            check('body', False, str(body)[:200])
            return 1
        check('标题存在', 'AI QQ Friends' in body)
        check('注入 NiceGUI 客户端', 'nicegui' in body.lower())
        check('socket.io 引导脚本', 'socket.io' in body.lower())

        print()
        print('=== 静态资源 ===')
        for name in ('nicegui.css', 'nicegui.js'):
            st2, _b = get('/_nicegui/3.6.1/static/' + name)
            check(name, st2 == 200, str(st2))

        print()
        print('注意：控件树经 websocket 下发，HTTP 只能验证服务与外壳；'
              '控件构建由 test_nicegui_pages.py 逐页验证。')
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=8)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        try:
            os.remove(launcher)
        except OSError:
            pass

    print()
    if FAILS:
        print('FAILED:', FAILS)
        return 1
    print('全部通过')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
