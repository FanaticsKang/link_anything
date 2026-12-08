"""托盘常驻：`link tray` 的入口（run）。托盘进程里跑现有的界面服务（ui.make_server：端口自动挑、令牌只存内存），
图标按 router 在不在线变色，点图标在默认浏览器里开界面，右键菜单四项——打开界面、启动 router、停止 router、退出。
退出只收托盘和界面服务，router 不动（它本来就是独立的后台进程）。
设计见 docs/superpowers/specs/2026-12-08-link-anything-tray-design.md。

模块顶层只 import 标准库与 link 自己的模块；pystray、Pillow 只在 _load_tray_libs 里、确定要起托盘时才 import——
link 的代码要保持纯标准库（要推到没外网的内网机，那边没有也不需要 pystray）。所以本模块不进 sync.LINK_MODULES，
也不被任何模块在顶层 import。
pythonw 没有控制台：标准输出与标准错误一并接到 <数据根>/log/tray.log（界面服务靠 print 往标准错误报错，不接过来
就丢了）；起不来就弹窗，不许静默失败。日志里不记带令牌的地址。
"""
import contextlib
import ctypes
import hashlib
import os
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path

from link import ops, ui

APP_TITLE = 'link_anything'              # 托盘图标的名字；致命错弹窗的标题是"<它> 启动失败"
LOG_NAME = 'log/tray.log'
POLL = 2.0                               # 图标跟着 router 状态刷新的间隔（秒）
DOUBLE_CLICK = 0.5                       # 两次开网页相隔不到这么久，第二次不算（Windows 双击间隔的缺省值）
# run() 返回前等在途的后台动作收尾的上限（秒）：启停各要等心跳，最多 ops.START_WAIT 秒
JOIN_WAIT = ops.START_WAIT + 2.0
COLORS = {'on': (46, 160, 67), 'off': (125, 125, 125)}      # 绿＝router 在线；灰＝不在线
TOOLTIP = {'on': 'link：router 在线', 'off': 'link：router 不在线'}
MENU_OPEN = '打开界面'
MENU_START = '启动 router'
MENU_STOP = '停止 router'
MENU_QUIT = '退出'
_ERROR_ALREADY_EXISTS = 183

_log_stream = None      # tray.log 的写端：run 期间有值；其余时候 _log 退回标准错误
_singleton = None       # 握着的互斥体句柄：握到进程结束（句柄一放，锁就没了）


def _line(message):
    """日志的一行：时刻在前。"""
    return '%s %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), message)


def _log(message):
    """托盘自己的日志一行。日志还没起来（或起不来）时退回标准错误——pythonw 下它是 None，那就没有去处，
    致命错的弹窗（fatal）才是给人看的那一条。"""
    line = _line(message)
    if _log_stream is not None:
        _log_stream.write(line)
    elif sys.stderr is not None:
        sys.stderr.write(line)


def _brief(exc):
    """一个异常的简述：类型与消息，压成一行。"""
    return '%s: %s' % (type(exc).__name__, ' '.join(str(exc).split()))


def _message_box(message):
    """弹一个带"错误"图标的系统对话框（0x10），等用户点掉才返回。非 Windows 没有它：日志没起来时退回标准错误。"""
    if os.name != 'nt':
        if _log_stream is None and sys.stderr is not None:
            sys.stderr.write(message + '\n')
        return
    ctypes.windll.user32.MessageBoxW(None, message, '%s 启动失败' % APP_TITLE, 0x10)


def fatal(message, root=None):
    """启动期的致命错误：日志留一行、弹窗（pythonw 没有控制台，不许静默失败）。返回退出码 1。
    日志还没起时给了 root，就先尽量往 <root>/log/tray.log 里补这一行（重复启动：那个数据根上有托盘在跑，
    日志写得到；pythonw 下标准错误是 None，不补就哪儿都没有）。写不进去不算数——弹窗才是给人看的。"""
    if _log_stream is None and root is not None:
        try:
            with _open_log(root) as stream:
                stream.write(_line(message))
        except OSError:
            pass
    _log(message)
    _message_box(message)
    return 1


@contextlib.contextmanager
def _stdio(stream):
    """标准输出与标准错误都指到 stream；离开时换回原来的（run 返回后进程多半就退出了——换回去是为了
    在同一个进程里再调用时不留后遗症，测试就是这么用的）。"""
    saved = sys.stdout, sys.stderr
    sys.stdout = sys.stderr = stream
    try:
        yield
    finally:
        sys.stdout, sys.stderr = saved


def _open_log(root):
    """以追加方式打开 <数据根>/log/tray.log（UTF-8、按行刷），目录没有就建。打不开抛 OSError。"""
    path = root / LOG_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    return open(path, 'a', encoding='utf-8', buffering=1)


def _acquire_singleton(root):
    """同一个数据根只许一个托盘进程：拿得住返回 True；已经被占（这个数据根上有托盘在跑）返回 False。
    用 Windows 的命名互斥体——进程死了系统自动放开，不留残锁。名字是数据根的散列：互斥体名只许一个部件
    （Local\\<名字>），照搬带反斜杠的路径 CreateMutexW 会报 3（路径找不到；2026-12-08 实测）。
    非 Windows 没有它，不做这一步。"""
    global _singleton
    if os.name != 'nt':
        return True
    key = str(root.resolve()).casefold()
    name = 'Local\\link_anything_tray_' + hashlib.sha256(key.encode('utf-8')).hexdigest()[:32]
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    ctypes.set_last_error(0)
    _singleton = kernel32.CreateMutexW(None, 0, name)
    if not _singleton:
        raise ctypes.WinError(ctypes.get_last_error())
    return ctypes.get_last_error() != _ERROR_ALREADY_EXISTS


def _alive(store):
    """router 在不在线，与界面顶栏那颗圆点同一个口径（ui.snapshot）：心跳文件读不出或坏了按不在线算。"""
    try:
        return store.router_alive()
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def _load_tray_libs():
    """这一刻才 import pystray 与 Pillow；没装抛 ImportError。返回 (pystray 模块, PIL.Image, PIL.ImageDraw)。"""
    import pystray
    from PIL import Image, ImageDraw
    return pystray, Image, ImageDraw


def _console_python():
    """给"请装 pystray"的提示配一个解释器路径，操作者照抄去装：pythonw 旁边那个 python.exe
    （旁边没有就还是本解释器）。"""
    sibling = Path(sys.executable).with_name('python.exe')
    return sibling if sibling.is_file() else Path(sys.executable)


def make_icons(Image, ImageDraw):
    """两种状态的图标：64×64 的圆点加白色描边（画法同参照工程 changan_chennel）。"""
    icons = {}
    for state, (r, g, b) in COLORS.items():
        image = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
        ImageDraw.Draw(image).ellipse(
            (5, 5, 59, 59), fill=(r, g, b, 255), outline=(255, 255, 255, 255), width=4)
        icons[state] = image
    return icons
