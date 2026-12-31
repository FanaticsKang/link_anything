"""托盘持有本机监控服务，关闭浏览器不停止监控。"""
import ctypes
import os
import sys
import threading
import webbrowser

from link import ui

APP_TITLE = 'LA · 桌面会话'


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
    icon = pystray.Icon(APP_TITLE, icon=image, title=APP_TITLE, menu=menu)
    server.consultation.notify = lambda: icon.notify('请打开监控页确认是否恢复原会话。', 'LA · 收到远程咨询')
    server.collaboration.notify = lambda: icon.notify('请打开工作台查看待办或需手动打开的原会话。', 'LA · 跨电脑协作')
    icon.run()


def run(data_root, port=0):
    problem = ui.port_problem(port)
    if problem:
        return fatal(problem)
    try:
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
