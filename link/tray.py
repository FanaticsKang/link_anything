"""托盘常驻：`link tray` 的入口（run）。托盘进程里跑现有的界面服务（ui.make_server：端口自动挑、令牌只存内存），
图标三态：灰＝router 不在线、绿＝在线且跨机全通、红＝在线但有跨机机器断，断的名单进悬停文字，点图标在默认浏览器里开界面，右键菜单四项——打开界面、启动 router、停止 router、退出。
退出只收托盘和界面服务，router 不动（它本来就是独立的后台进程）。
设计见 docs/superpowers/specs/2026-12-08-link-anything-tray-design.md；图标改 L 三态的补订见 docs/superpowers/specs/2026-12-09-link-anything-tray-l-icon-design.md。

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

from link import machines, ops, ui

APP_TITLE = 'link_anything'              # 托盘图标的名字；致命错弹窗的标题是"<它> 启动失败"
LOG_NAME = 'log/tray.log'
POLL = 2.0                               # 图标跟着 router 状态刷新的间隔（秒）
DOUBLE_CLICK = 0.5                       # 两次开网页相隔不到这么久，第二次不算（Windows 双击间隔的缺省值）
# run() 返回前等在途的后台动作收尾的上限（秒）：启停各要等心跳，最多 ops.START_WAIT 秒
JOIN_WAIT = ops.START_WAIT + 2.0
COLORS = {'off': (125, 125, 125), 'on': (46, 160, 67), 'warn': (229, 83, 75)}   # 灰＝不在线；绿＝在线且跨机全通；红＝在线但有跨机断
TOOLTIP = {'off': 'link：router 不在线', 'on': 'link：router 在线'}
WARN_TOOLTIP = 'link：router 在线；跨机断：'    # 悬停里接顿号隔开的机器名（_connection 只在非空名单时给 warn）
TIP_LIMIT = 120                          # 悬停文字总长上限：Windows 的 szTip 是 128 字定长缓冲，pystray 塞超了是抛 ValueError 不是截断，留 8 字余量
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


def _broken(store):
    """跨机里「断」了的机器名（machines 文件名序）：只看建完（phase=ready）且钩子已装的
    机器——sync 不是 online（offline，或建好了还没通过第一轮的 none、乃至不认识的值）都算
    断，宁可误报不可漏报；建到一半与删光回 idle 的不算。记录里 machine 不是非空字符串的
    跳过（悬停里写不出名字）。清单读不出按没有机器算，不让一个坏文件拖垮图标（同 _alive
    的口径）。"""
    try:
        recs = machines.list_machines(store)
    except (OSError, ValueError, TypeError, AttributeError):
        return []
    return [rec.get('machine') for rec in recs
            if rec.get('phase') == 'ready' and rec.get('hooks_installed')
            and rec.get('sync') != 'online'
            and isinstance(rec.get('machine'), str) and rec.get('machine')]


def _connection(store):
    """托盘图标的状态与断的机器名单：('off', [])＝router 不在线（心跳口径同 _alive）；
    ('on', [])＝在线且跨机全通（包括没有跨机机器）；('warn', 名单)＝在线但有断的。"""
    if not _alive(store):
        return 'off', []
    broken = _broken(store)
    return ('warn', broken) if broken else ('on', [])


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
    """三种状态的图标：64×64 的圆角 L 加白色描边（大写 L＝link；白描边画法同参照工程
    changan_chennel 的圆点——色块之下垫一圈放大两像素的白色同形）。"""
    icons = {}
    for state, (r, g, b) in COLORS.items():
        image = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        for grow, color in ((2, (255, 255, 255, 255)), (0, (r, g, b, 255))):
            draw.rounded_rectangle((12 - grow, 6 - grow, 26 + grow, 58 + grow), radius=4 + grow, fill=color)
            draw.rounded_rectangle((12 - grow, 44 - grow, 54 + grow, 58 + grow), radius=4 + grow, fill=color)
        icons[state] = image
    return icons


class RouterControl:
    """托盘这一侧的 router 启停：调的就是网页那两个按钮背后的 ops.start_router／ops.stop_router，结果写日志。
    启动与网页的"启动"共用 UiServer.start_lock（同一时刻只许一个在启停）：网页那边正在启动就等它完事，
    等到了多半是 already_running。"""

    def __init__(self, server):
        self._server = server

    def start(self) -> str:
        """拉起 router 并等它写出心跳，返回 ops.start_router 的结果。"""
        with self._server.start_lock:
            return self._report('启动 router', ops.start_router)

    def stop(self) -> str:
        """请 router 退出并等它的心跳变旧，返回 ops.stop_router 的结果。"""
        return self._report('停止 router', ops.stop_router)

    def _report(self, verb, work) -> str:
        """调 work(store)，把结果写进日志并返回。ops 抛的任何异常只留整段、返回 'error'——接任何异常，
        同界面的两个接口（心跳文件坏了时 router_alive() 抛的不是 OSError）。"""
        try:
            outcome = work(self._server.store)
        except Exception:  # noqa: BLE001
            _log('%s：出错\n%s' % (verb, traceback.format_exc()))
            return 'error'
        if outcome == 'no_heartbeat':
            _log('%s：拉起了，%s 秒内没有写出心跳，原因看 log/router-stderr.log' % (verb, ops.START_WAIT))
        else:
            _log('%s：%s' % (verb, outcome))
        return outcome


class Tray:
    """托盘的可见部分：一个图标（三态：灰＝router 不在线、绿＝在线且跨机全通、红＝在线但有跨机机器断，
    断的名单进悬停文字）、四项菜单（动作转给 start／stop，"退出"停图标）。
    怎么起服务、怎么启停 router 都不在这里——这里只管显示什么、点了调谁。"""

    def __init__(self, libs, *, connection, url, start, stop, clock=time.monotonic, poll=POLL,
                 confirm_quit=None):
        pystray, Image, ImageDraw = libs
        self._connection, self._url, self._start, self._stop = connection, url, start, stop
        self._clock, self._poll = clock, poll
        self._exiting = threading.Event()
        self._icons = make_icons(Image, ImageDraw)
        self._shown = ('off', ())       # 上一次刷出来的（状态，断的机器名单）：全都没变就不动托盘
        self._last_open = None          # 上一次开网页的时刻：连点只开一次
        self._refresh_lock = threading.Lock()   # 刷新循环与菜单动作都会 refresh：不许两个线程同时换图标
        self._workers = []              # 后台线程的句柄：run() 返回前等它们收尾
        self._icon = pystray.Icon(
            APP_TITLE, icon=self._icons['off'], title=TOOLTIP['off'], menu=pystray.Menu(
                # pystray 的 Windows 后端每次左键抬起都触发默认项：单击就开，双击触发两次（_open 里挡掉第二次）
                pystray.MenuItem(MENU_OPEN, self._open, default=True),
                pystray.MenuItem(MENU_START, lambda icon, item: self.background(self._do_start)),
                pystray.MenuItem(MENU_STOP, lambda icon, item: self.background(self._do_stop)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(MENU_QUIT, lambda icon, item: self.background(
                    lambda: self._icon.stop() if confirm_quit is None or confirm_quit() else None)),
            ))

    def run(self) -> None:
        """阻塞到用户点"退出"；必须在主线程调用（pystray 的要求）。返回前等在途的后台动作收尾——
        它们正在写的日志行要落盘，之后调用方才会关掉日志。"""
        try:
            self._icon.run(setup=self._setup)
        finally:
            self._exiting.set()
            deadline = self._clock() + JOIN_WAIT
            for worker in list(self._workers):
                worker.join(max(0.0, deadline - self._clock()))

    def background(self, work) -> None:
        """把 work 放后台线程跑：菜单回调跑在 pystray 的消息线程上，在那里等（启停各要等心跳、
        最多 ops.START_WAIT 秒）会卡住托盘。"""
        worker = threading.Thread(target=work, daemon=True, name='link-tray-action')
        self._workers.append(worker)
        worker.start()

    def refresh(self) -> None:
        """按 connection() 的最新结果换图标与悬停文字：状态变了换图标，状态或断的名单变了
        都更新文字（warn 之下又断一台、或断的那台恢复了，"断的是哪几台"要跟着变）；
        全都没变就不碰托盘。断的机器太多、悬停写不下全部名字时（Windows 的悬停是定长缓冲，
        超长 pystray 是抛错不是截断）按 TIP_LIMIT 从头贪心收名字，尾缀"…"。"""
        with self._refresh_lock:
            state, broken = self._connection()
            shown = (state, tuple(broken))
            if shown == self._shown:
                return
            changed = state != self._shown[0]
            self._shown = shown
            if changed:
                self._icon.icon = self._icons[state]
            if state == 'warn':
                tip = WARN_TOOLTIP + '、'.join(broken)
                if len(tip) > TIP_LIMIT:        # 写不下：从头贪心收名字，收到再加下一个会超为止，尾缀"…"
                    taken, used = [], len(WARN_TOOLTIP)
                    for name in broken:
                        extra = len(name) + (1 if taken else 0)    # 名字前那一下顿号
                        if used + extra + 1 > TIP_LIMIT:           # +1 留给"…"；名字有界，第一个总收得下
                            break
                        taken.append(name)
                        used += extra
                    tip = WARN_TOOLTIP + '、'.join(taken) + '…'
                self._icon.title = tip
            else:
                self._icon.title = TOOLTIP[state]

    def _setup(self, icon) -> None:
        icon.visible = True
        self.refresh()
        threading.Thread(target=self._refresh_loop, daemon=True, name='link-tray-refresh').start()

    def _refresh_loop(self) -> None:
        while not self._exiting.wait(self._poll):
            self.refresh()

    def _open(self, icon, item) -> None:
        now = self._clock()
        if self._last_open is not None and now - self._last_open < DOUBLE_CLICK:
            return
        self._last_open = now
        try:
            opened = webbrowser.open(self._url)
        except Exception as e:  # noqa: BLE001  打不开浏览器不算托盘的错：留一行（不带地址——地址里有令牌），照常跑
            _log('没能打开浏览器（%s），请从右键菜单再试"打开界面"' % _brief(e))
            return
        if not opened:
            _log('没能打开浏览器，请从右键菜单再试"打开界面"')

    def _do_start(self) -> None:
        self._start()
        self.refresh()

    def _do_stop(self) -> None:
        self._stop()
        self.refresh()


def run(data_root, port=0) -> int:
    """`link tray` 的入口：跑到用户点"退出"，返回退出码——正常退出 0；起不来 1（弹窗说明原因）。
    数据根与端口同 link ui（LINK_DATA 覆盖，否则 <代码根>/data；端口 0 表示自动挑一个空闲的）。"""
    try:
        return _run(Path(data_root), port)
    except Exception as e:  # noqa: BLE001  pythonw 没有控制台：组装段的任何意外失败都要弹窗，不许静默
        _log('启动失败：\n%s' % traceback.format_exc())
        return fatal('启动失败：%s' % _brief(e))


def _run(root, port) -> int:
    """启动序列的前半段（spec §4.3）：端口校验、重复启动检测、起日志；之后交给 _serve。"""
    global _log_stream
    problem = ui.port_problem(port)
    if problem is not None:
        return fatal(problem)
    if not _acquire_singleton(root):
        return fatal('link 托盘已经在运行（数据根 %s）。' % root, root)
    try:
        log = _open_log(root)
    except OSError as e:
        return fatal('起不了运行日志 %s：%s' % (root / LOG_NAME, _brief(e)))
    _log_stream = log
    try:
        with _stdio(log):
            return _serve(root, port, log)
    finally:
        _log_stream = None
        log.close()


def _confirm_quit(server):
    live = [t for t in server.terminals.list_terminals() if not t['exited']]
    if not live:
        return True
    names = '\n'.join(f"{t['runtime']}  ·  PID {t['pid']}" for t in live)
    message = f'退出会结束以下内嵌进程。外部终端保持运行。\n\n{names}\n\n确定退出？'
    return ctypes.windll.user32.MessageBoxW(None, message, APP_TITLE, 0x124) == 6


def _serve(root, port, log) -> int:
    """启动序列的后半段：装库、起界面服务、起托盘，阻塞到退出。调用方保证日志已起、标准输出与标准错误已接好。"""
    try:
        libs = _load_tray_libs()
    except ImportError:
        return fatal('没有装 pystray。请在终端执行：\n"%s" -m pip install pystray' % _console_python())
    try:
        server = ui.make_server(root, port=port)
    except OSError as e:
        return fatal('界面服务起不来（端口可能已被占用，换一个端口再试）：%s' % e)
    threading.Thread(target=server.serve_forever, name='link-tray-ui', daemon=True).start()
    try:
        from link import flows   # 函数内 import（同 ui.run：flows 的函数里 import ops，顶层互 import 会成环）
        native = os.environ.get('LINK_WORKSPACE') == '1'
        rids = [] if native else flows.resume(server.store)
        _log('已启动：界面服务 http://%s:%d（令牌只在本进程内存里），数据根 %s%s' % (
            ui.HOST, server.server_address[1], root, '；续做：%s' % '，'.join(rids) if rids else ''))
        control = RouterControl(server)
        tray = Tray(libs, connection=lambda: _connection(server.store),
                    url=server.workspace_url if native else server.url,
                    start=control.start, stop=control.stop, confirm_quit=lambda: _confirm_quit(server))
        if native:
            from link.model_catalog import Catalog
            server.model_catalog = Catalog()
            server.model_catalog.start()
            tray.background(lambda: tray._open(None, None))
        tray.background(control.start)      # 启动时 router 不在线就拉起：放后台，不挡图标出现
    except Exception:  # noqa: BLE001  日志还开着：先把整段记进 tray.log，再交给 run() 的兜底弹窗
        server.shutdown()
        server.server_close()
        _log('启动失败：\n%s' % traceback.format_exc())
        raise
    try:
        tray.run()
    except Exception:  # noqa: BLE001
        _log('托盘出了错：\n%s' % traceback.format_exc())
        server.shutdown()
        server.server_close()
        log.flush()
        _message_box('托盘启动失败，详情见 log\\tray.log。')
        os._exit(1)     # pystray 起托盘的那个线程不是守护线程：托盘没就绪就出了错，它还卡着，正常返回会让进程挂死
    server.shutdown()
    server.server_close()
    _log('已退出')
    log.flush()
    return 0
