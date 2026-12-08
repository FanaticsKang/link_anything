"""tray 测试：托盘常驻的编排（link/tray.py）。pystray、Pillow 用替身顶替——不依赖机器上真装了 pystray
（link 的代码要推到没有 pystray 的内网机），弹窗与互斥体换成可断言的桩，router 的启停与续做 mock 掉：
这里只测托盘这一层——谁被调、调了几次、日志写了什么、退出码是多少。界面服务用真的（起在临时数据根上、
端口自动挑）。真装了 pystray 与 Pillow 的机器上另跑一条对真实库的测试（没装就跳过）。"""
import contextlib
import http.client
import io
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from link import tray, ui
from link.store import Store

TOKEN = 'test-token'
URL = 'http://127.0.0.1:8787/#token=' + TOKEN       # 只搭图标这一层的单测用的地址（run 那一层用真服务给的地址）
GREEN = (46, 160, 67, 255)
GRAY = (125, 125, 125, 255)


def _real_libs():
    """真装了 pystray 与 Pillow 就返回 (pystray, PIL.Image, PIL.ImageDraw)，没装返回 None。
    必须在顶替之前调用：顶替之后 import pystray 取到的是替身。"""
    try:
        import pystray
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    return pystray, Image, ImageDraw


def _wait(predicate, timeout=5.0):
    """每 10 毫秒问一次 predicate，拿到真值就返回 True；到时限还没等到返回 False。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class _FakeMenuItem:
    def __init__(self, text, action, default=False):
        self.text, self.action, self.default = text, action, default


class _FakeMenu:
    """真的 pystray.Menu 迭代时分隔线也在里面（它自己也是一项，文字是 '- - - -'）：替身照办。"""
    SEPARATOR = _FakeMenuItem('- - - -', None)

    def __init__(self, *items):
        self.items = tuple(items)

    def __iter__(self):
        return iter(self.items)


def menu_texts(pystray, menu):
    """菜单里各项的文字，去掉分隔线。"""
    return [item.text for item in menu if item is not pystray.Menu.SEPARATOR]


class FakePyStray(types.ModuleType):
    """顶替 pystray 的模块对象：import pystray 时从 sys.modules 里取到的就是它。只实现托盘用到的名字，
    语义照 pystray——Icon() 触发默认项（Windows 后端在每次左键抬起时就这么调），菜单项的动作收 (icon, item)。
    run(setup) 里先调 setup、再调测试挂的 on_run，然后停到 stop() 为止：测试在 on_run 里点击、选菜单、断言。"""

    def __init__(self):
        super().__init__('pystray')
        self.MenuItem, self.Menu = _FakeMenuItem, _FakeMenu
        self.on_run = None
        self.run_error = None
        self.last = None
        module = self

        class Icon:
            # 参数名照真的 pystray.Icon(name, icon=None, title=None, menu=None)
            def __init__(ic, name, icon=None, title='', menu=None):
                ic.name, ic._icon, ic.title, ic.menu = name, icon, title, menu
                ic.visible = False
                ic.icon_sets = 0             # 图标被重设的次数（测"状态没变不重设"）
                ic._stopped = threading.Event()
                module.last = ic

            @property
            def icon(ic):
                return ic._icon

            @icon.setter
            def icon(ic, value):
                ic._icon = value
                ic.icon_sets += 1

            def __call__(ic):
                for item in ic.menu:
                    if item.default:
                        item.action(ic, item)

            def run(ic, setup):
                setup(ic)
                if module.run_error is not None:
                    raise module.run_error
                if module.on_run is not None:
                    module.on_run(ic)
                ic._stopped.wait()

            def stop(ic):
                ic._stopped.set()

            @property
            def stopped(ic):
                return ic._stopped.is_set()

            def choose(ic, text):
                """右键菜单里点一项。"""
                item = next(i for i in ic.menu if i.text == text)
                item.action(ic, item)

        self.Icon = Icon


class _FakeImage:
    def __init__(self, mode, size, color):
        self.mode, self.size, self.color, self.fill = mode, size, color, None


class _FakeImageDraw:
    def __init__(self, image):
        self.image = image

    def ellipse(self, bbox, fill=None, outline=None, width=1):
        self.image.fill = fill


class FakePil:
    """顶替 PIL、PIL.Image、PIL.ImageDraw：图标画成什么样记在 image.fill 上（真库里是画在像素里）。"""

    def __init__(self):
        self.Image = types.ModuleType('PIL.Image')
        self.Image.new = _FakeImage
        self.ImageDraw = types.ModuleType('PIL.ImageDraw')
        self.ImageDraw.Draw = _FakeImageDraw


class _TrayCase(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / 'data'
        self.real_libs = _real_libs()                  # 真的 pystray、Pillow：要在顶替之前取
        self.fake, self.pil = FakePyStray(), FakePil()
        self._start(mock.patch.dict(sys.modules, {
            'pystray': self.fake, 'PIL': self.pil, 'PIL.Image': self.pil.Image,
            'PIL.ImageDraw': self.pil.ImageDraw}))
        self.box = self._start(mock.patch('link.tray._message_box'))
        self.acquire_patcher = mock.patch('link.tray._acquire_singleton', return_value=True)
        self.acquire = self._start(self.acquire_patcher)
        self.open_browser = self._start(
            mock.patch('link.tray.webbrowser.open', return_value=True))
        self.started, self.stopped = threading.Event(), threading.Event()
        self.start_router = self._start(mock.patch(
            'link.ops.start_router', side_effect=lambda store: self._done(self.started, 'started')))
        self.stop_router = self._start(mock.patch(
            'link.ops.stop_router', side_effect=lambda store: self._done(self.stopped, 'stopped')))
        self.resume = self._start(mock.patch('link.flows.resume', return_value=[]))
        real_make_server, self.servers = ui.make_server, []

        def make_server(data_root, token=None, port=0):
            # 界面服务用真的（起在临时数据根上），只把令牌定死：拿得到 server.url，好断言"开的是它"
            server = real_make_server(data_root, token=TOKEN, port=port)
            self.servers.append(server)
            return server

        self.make_server = self._start(mock.patch('link.ui.make_server', side_effect=make_server))
        self.addCleanup(self._close_servers)

    def _start(self, patcher):
        """打一个补丁到用例结束，返回替身。mock 一律 start／stop 配 addCleanup——补丁对象留着，
        用例里随时可以从它手里取回断言（出了 with 块再读 call_count 是 AttributeError）。"""
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _close_servers(self):
        for server in self.servers:
            server.server_close()

    @staticmethod
    def _done(event, outcome):
        event.set()
        return outcome

    def make_tray(self, alive=lambda: False, **overrides):
        """不经 run、直接搭一个托盘：图标与菜单这一层的单测用。start／stop 默认是 Mock，可以换掉。"""
        kwargs = dict(alive=alive, url=URL, start=mock.Mock(), stop=mock.Mock())
        kwargs.update(overrides)
        return tray.Tray((self.fake, self.pil.Image, self.pil.ImageDraw), **kwargs)

    def run_tray(self, on_run=None, port=0):
        """跑一遍 tray.run()。on_run(icon) 在托盘起来之后（图标可见、界面服务在听、启动时的 router 拉起
        已发出）被调一次——在里面点击、选菜单、断言；它返回后自动点"退出"，run() 随之返回。返回退出码。
        on_run 里的断言失败不从这里抛：_serve 会把 run() 里的异常当"托盘出错"收走，所以先存下来、
        run() 返回后再抛。"""
        problems = []

        def hook(icon):
            try:
                self.assertTrue(self.started.wait(5), '启动时没有去拉 router')
                if on_run is not None:
                    on_run(icon)
            except BaseException as e:
                problems.append(e)
            finally:
                icon.choose(tray.MENU_QUIT)

        self.fake.on_run = hook
        code = tray.run(self.root, port=port)
        if problems:
            raise problems[0]
        return code

    def log_text(self):
        return (self.root / 'log' / 'tray.log').read_text(encoding='utf-8')

    @staticmethod
    def _get(port, path):
        """直接向界面服务发一个 GET（http.client 不经代理），返回 (状态码, 正文)。"""
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        try:
            conn.request('GET', path)
            res = conn.getresponse()
            return res.status, res.read()
        finally:
            conn.close()

    @staticmethod
    def _logged(work):
        """跑 work()，把它写到标准错误上的东西收下来（日志没起时 _log 退回标准错误）：返回 (结果, 文本)。"""
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            return work(), err.getvalue()


class TestHelpers(_TrayCase):

    def test_alive_treats_a_broken_heartbeat_as_offline(self):
        # 与界面顶栏那颗圆点同一个口径：没有心跳、心跳文件读不出、读出来不是对象，都按不在线算
        store = Store(self.tmp)
        heartbeat = self.tmp / 'router.heartbeat'
        self.assertIs(tray._alive(store), False)
        for broken in ('不是 JSON', '[1]'):
            with self.subTest(broken=broken):
                heartbeat.write_text(broken, encoding='utf-8')
                self.assertIs(tray._alive(store), False)
        store.write_heartbeat()
        self.assertIs(tray._alive(store), True)

    def test_open_log_appends_into_a_log_that_did_not_exist(self):
        for line in ('第一行', '第二行'):
            with tray._open_log(self.root) as stream:   # 目录没有就建；追加不覆盖
                stream.write(line + '\n')
        self.assertEqual((self.root / 'log' / 'tray.log').read_text(encoding='utf-8'), '第一行\n第二行\n')

    def test_stdio_sends_both_streams_to_the_log_and_restores_them(self):
        saved = sys.stdout, sys.stderr
        with tray._open_log(self.root) as stream, tray._stdio(stream):
            self.assertIs(sys.stdout, stream)
            self.assertIs(sys.stderr, stream)
            print('标准输出的一行')
            print('标准错误的一行', file=sys.stderr)
        self.assertEqual((sys.stdout, sys.stderr), saved)
        self.assertEqual((self.root / 'log' / 'tray.log').read_text(encoding='utf-8'),
                         '标准输出的一行\n标准错误的一行\n')

    def test_fatal_before_the_log_exists_writes_into_tray_log_and_pops_a_box(self):
        message = 'link 托盘已经在运行（数据根 %s）。' % self.root
        rc, err = self._logged(lambda: tray.fatal(message, self.root))
        self.assertEqual(rc, 1)
        self.box.assert_called_once_with(message)
        self.assertIn(message, err)                     # 标准错误上也有一行：在终端里跑的时候看得见
        text = (self.root / 'log' / 'tray.log').read_text(encoding='utf-8')
        self.assertEqual(text.count('\n'), 1, repr(text))   # 日志里恰好一行
        self.assertTrue(text.endswith(message + '\n'), repr(text))

    def test_fatal_without_a_root_leaves_no_file(self):
        # 端口不合法：还没到建目录那一步，什么文件都不留
        rc, err = self._logged(lambda: tray.fatal('错误：--port 不能用 80'))
        self.assertEqual((rc, self.root.exists()), (1, False))
        self.box.assert_called_once_with('错误：--port 不能用 80')
        self.assertIn('错误：--port 不能用 80', err)

    def test_console_python_is_the_python_next_to_the_interpreter(self):
        python = tray._console_python()
        self.assertEqual(python.name, 'python.exe')      # 提示里给的是带控制台的那个：操作者照抄去装 pystray
        self.assertEqual(python.parent, Path(sys.executable).parent)

    def test_the_remote_module_list_still_imports_without_pystray(self):
        # 对面的机器没有 pystray：远端自检清单（sync.LINK_MODULES）里的模块一个都不许在顶层 import link.tray，
        # link.tray 也不许进那张清单——起一个新解释器、把 pystray 堵死，照清单逐个 import
        probe = ('import importlib, sys; sys.modules["pystray"] = None; sys.modules["PIL"] = None\n'
                 'from link import sync\n'
                 'for name in sync.LINK_MODULES:\n'
                 '    importlib.import_module("link." + name)\n'
                 'print("TRAY" if "link.tray" in sys.modules else "CLEAN")\n')
        r = subprocess.run([sys.executable, '-c', probe], capture_output=True, text=True, timeout=60,
                           cwd=str(Path(tray.__file__).resolve().parent.parent))
        self.assertEqual((r.returncode, r.stdout.strip()), (0, 'CLEAN'), r.stderr)

    @unittest.skipUnless(os.name == 'nt', '命名互斥体只有 Windows 有')
    def test_singleton_mutex_holds_per_data_root(self):
        real = self.acquire_patcher.temp_original      # 补丁生效期间它手里留着真函数（get_original 会取到替身）
        try:
            self.assertTrue(real(self.root))
            self.assertFalse(real(self.root))           # 同一个数据根再来一个：拿不住
            self.assertFalse(real(self.tmp / 'DATA'))    # 大小写不同也算同一个：归一以后才散列
            self.assertTrue(real(self.tmp / 'other'))    # 别的数据根不相干
        finally:
            tray._singleton = None

    def test_singleton_check_is_skipped_off_windows(self):
        real = self.acquire_patcher.temp_original
        with mock.patch('link.tray.os.name', 'posix'):
            self.assertIs(real(self.root), True)
            self.assertIs(real(self.root), True)      # Windows 之外不做这一步：拿多少次都放行
