"""托盘持有本机监控服务，关闭浏览器不停止监控。"""
import ctypes
import hashlib
import os
from pathlib import Path
import sys
import threading
import webbrowser

from link import ui

APP_TITLE = 'LA · 桌面会话'
_singleton = None


def _acquire_singleton(root):
    global _singleton
    if os.name != 'nt':
        return True
    key = str(root.resolve()).casefold()
    name = 'Local\\link_anything_tray_' + hashlib.sha256(key.encode()).hexdigest()[:32]
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    ctypes.set_last_error(0)
    handle = kernel.CreateMutexW(None, 0, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:
        kernel.CloseHandle(ctypes.c_void_p(handle))
        return False
    _singleton = handle
    return True


def _notice(message):
    if os.name == 'nt':
        ctypes.windll.user32.MessageBoxW(None, message, APP_TITLE, 0x30)
    elif sys.stderr:
        sys.stderr.write(message + '\n')


def fatal(message, root=None):
    _notice(message)
    return 1


def _show(server):
    import pystray
    from PIL import Image, ImageDraw

    def open_page(icon, item):
        try:
            if webbrowser.open(server.url):
                return
        except (OSError, webbrowser.Error):
            pass
        _notice('无法打开浏览器，请稍后重试。')

    image = Image.new('RGBA', (64, 64))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((2, 2, 62, 62), radius=15, fill='#147567')
    draw.line([(21, 15), (21, 46), (46, 46)], fill='white', width=9)
    menu = pystray.Menu(
        pystray.MenuItem('打开监控页', open_page, default=True),
        pystray.MenuItem('退出', lambda icon, item: icon.stop()),
    )
    pystray.Icon(APP_TITLE, icon=image, title=APP_TITLE, menu=menu).run()


def run(data_root, port=0):
    problem = ui.port_problem(port)
    if problem:
        return fatal(problem)
    try:
        if not _acquire_singleton(Path(data_root)):
            return fatal('此目录的 LA 托盘已在运行，请检查并退出旧版。')
        with ui.make_server(data_root, port=port) as server:
            if server.warning:
                _notice(server.warning)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                _show(server)
            finally:
                server.shutdown()
                thread.join()
        return 0
    except Exception as exc:
        return fatal(f'监控服务启动失败。{exc}')
