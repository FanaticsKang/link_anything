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
RED = (229, 83, 75, 255)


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

    def rounded_rectangle(self, bbox, radius=0, fill=None, outline=None, width=1):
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

    def make_tray(self, connection=lambda: ('off', []), **overrides):
        """不经 run、直接搭一个托盘：图标与菜单这一层的单测用。start／stop 默认是 Mock，可以换掉。"""
        kwargs = dict(connection=connection, url=URL, start=mock.Mock(), stop=mock.Mock())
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

    def test_broken_reads_machine_records_with_the_page_judgment(self):
        from link import machines
        store = Store(self.tmp)
        self.assertEqual(tray._broken(store), [])              # 没有机器：空
        def ready(name, sync):
            machines.new_machine_record(store, name, 'host')
            machines.update_machine(store, name, phase='ready', hooks_installed=True)
            machines.update_sync(store, name, sync=sync, reason=None)
        ready('changan', 'online')
        ready('nurec', 'offline')
        self.assertEqual(tray._broken(store), ['nurec'])       # offline 算断；按 machines 文件名序
        machines.update_sync(store, 'changan', sync='none', reason=None)
        self.assertEqual(tray._broken(store), ['changan', 'nurec'])   # 建好了没通过第一轮也算断

    def test_broken_counts_only_ready_hooked_machines(self):
        from link import machines
        store = Store(self.tmp)
        machines.new_machine_record(store, 'building', 'host')         # 建到一半
        machines.update_machine(store, 'building', phase='deploying')
        machines.update_sync(store, 'building', sync='offline', reason=None)
        machines.new_machine_record(store, 'nohook', 'host')           # 就绪但钩子没装
        machines.update_machine(store, 'nohook', phase='ready')
        machines.update_sync(store, 'nohook', sync='offline', reason=None)
        machines.new_machine_record(store, 'gone', 'host')             # 删光回 idle：记录留着
        machines.update_machine(store, 'gone', phase='idle', hooks_installed=True)
        machines.update_sync(store, 'gone', sync='offline', reason=None)
        self.assertEqual(tray._broken(store), [])

    def test_broken_skips_handbroken_records_and_weird_sync_values(self):
        from link import machines
        store = Store(self.tmp)
        (self.tmp / 'machines').mkdir()
        (self.tmp / 'machines' / 'bad.json').write_text(
            '{"phase": "ready", "sync": "online"}', encoding='utf-8')   # 缺 machine 名：跳过
        self.assertEqual(tray._broken(store), [])
        machines.new_machine_record(store, 'weird', 'host')
        machines.update_machine(store, 'weird', phase='ready', hooks_installed=True)
        machines.update_sync(store, 'weird', sync='unknown', reason=None)
        self.assertEqual(tray._broken(store), ['weird'])               # 不认识的 sync 值按断算

    def test_broken_tolerates_a_failing_machine_listing(self):
        store = Store(self.tmp)
        with mock.patch('link.tray.machines.list_machines', side_effect=OSError('盘没了')):
            self.assertEqual(tray._broken(store), [])                  # 清单读不出：按没有机器算

    def test_connection_states(self):
        from link import machines
        store = Store(self.tmp)
        self.assertEqual(tray._connection(store), ('off', []))         # 心跳不在：灰
        store.write_heartbeat()
        self.assertEqual(tray._connection(store), ('on', []))          # 在线、没断的机器：绿
        machines.new_machine_record(store, 'changan', 'host')
        machines.update_machine(store, 'changan', phase='ready', hooks_installed=True)
        machines.update_sync(store, 'changan', sync='offline', reason=None)
        self.assertEqual(tray._connection(store), ('warn', ['changan']))
        machines.update_sync(store, 'changan', sync='online', reason=None)
        self.assertEqual(tray._connection(store), ('on', []))          # 恢复了：回绿，名字消失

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


class TestRouterControl(_TrayCase):

    def _server(self):
        return ui.make_server(self.root)              # 上面的替身：真服务，令牌定死

    def test_start_holds_the_page_lock_while_starting(self):
        server = self._server()
        seen = []
        self.start_router.side_effect = lambda store: (seen.append(server.start_lock.locked()), 'started')[1]
        outcome, log = self._logged(lambda: tray.RouterControl(server).start())
        self.assertEqual((outcome, seen), ('started', [True]))    # 调 ops 的时候锁在手里：与网页的"启动"互斥
        self.assertFalse(server.start_lock.locked())              # 完事放开
        self.assertEqual(log.count('\n'), 1, repr(log))
        self.assertIn('启动 router：started', log)

    def test_start_waits_for_a_start_the_page_has_in_flight(self):
        server = self._server()
        control = tray.RouterControl(server)

        def wait_it_out():
            worker = threading.Thread(target=control.start)
            with server.start_lock:                  # 网页那边正在启动：start_lock 被它握着
                worker.start()
                self.assertFalse(self.started.wait(0.3))  # 托盘的启动在等锁，还没去拉
            worker.join(5)

        _, log = self._logged(wait_it_out)           # 整段接着标准错误：后台线程写的那行日志也要收到
        self.assertTrue(self.started.is_set())
        self.assertIn('启动 router：started', log)
        self.assertFalse(server.start_lock.locked())

    def test_outcomes_are_logged(self):
        control = tray.RouterControl(self._server())
        cases = [(control.start, self.start_router, 'already_running', '启动 router：already_running'),
                 (control.start, self.start_router, 'no_heartbeat',
                  '启动 router：拉起了，8.0 秒内没有写出心跳，原因看 log/router-stderr.log'),
                 (control.stop, self.stop_router, 'stopped', '停止 router：stopped'),
                 (control.stop, self.stop_router, 'not_running', '停止 router：not_running'),
                 (control.stop, self.stop_router, 'still_running', '停止 router：still_running')]
        for work, spy, outcome, line in cases:
            with self.subTest(outcome=outcome):
                spy.side_effect = None               # 不再走"报事件"的那条：直接给结果
                spy.return_value = outcome
                got, log = self._logged(work)
                self.assertEqual(got, outcome)
                self.assertEqual(log.count('\n'), 1, repr(log))    # 一个结果一行，没有别的
                self.assertIn(line, log)
                self.box.assert_not_called()           # 只记日志，不弹窗

    def test_ops_error_is_logged_in_full_and_not_raised(self):
        self.start_router.side_effect = RuntimeError('心跳文件坏了')
        outcome, log = self._logged(lambda: tray.RouterControl(self._server()).start())
        self.assertEqual(outcome, 'error')
        self.assertIn('启动 router：出错\n', log)
        self.assertIn('Traceback', log)
        self.assertIn('RuntimeError: 心跳文件坏了', log)
        self.assertFalse(self.started.is_set())
        self.box.assert_not_called()                   # ops 出错也只记日志，不弹窗


class TestTrayIcon(_TrayCase):

    def test_icon_follows_router_and_only_changes_when_it_changes(self):
        state = {'conn': ('off', [])}
        t = self.make_tray(connection=lambda: state['conn'])
        icon = t._icon
        self.assertIs(icon, self.fake.last)
        self.assertEqual((icon.icon.fill, icon.title, icon.icon_sets), (GRAY, 'link：router 不在线', 0))
        t.refresh()                                  # 还是不在线：没变不动图标
        self.assertEqual(icon.icon_sets, 0)
        state['conn'] = ('on', [])
        t.refresh()
        self.assertEqual((icon.icon.fill, icon.title, icon.icon_sets), (GREEN, 'link：router 在线', 1))
        t.refresh()                                  # 还是在线：不重设
        self.assertEqual(icon.icon_sets, 1)
        state['conn'] = ('off', [])
        t.refresh()
        self.assertEqual((icon.icon.fill, icon.title, icon.icon_sets), (GRAY, 'link：router 不在线', 2))

    def test_warn_state_shows_red_and_names_the_broken_machines(self):
        conn = {'state': 'warn', 'broken': ['changan', 'nurec']}
        t = self.make_tray(connection=lambda: (conn['state'], conn['broken']))
        icon = t._icon
        self.assertEqual((icon.icon.fill, icon.title, icon.icon_sets), (GRAY, 'link：router 不在线', 0))
        t.refresh()
        self.assertEqual((icon.icon.fill, icon.title, icon.icon_sets),
                         (RED, 'link：router 在线；跨机断：changan、nurec', 1))
        conn['broken'] = ['changan']                 # 还是 warn 但名单变了：换文字、不换图标
        t.refresh()
        self.assertEqual((icon.icon.fill, icon.title, icon.icon_sets),
                         (RED, 'link：router 在线；跨机断：changan', 1))
        conn['state'], conn['broken'] = 'on', []
        t.refresh()
        self.assertEqual((icon.icon.fill, icon.title, icon.icon_sets), (GREEN, 'link：router 在线', 2))

    def test_warn_tooltip_is_clipped_when_the_names_do_not_fit(self):
        # Windows 的悬停是 128 字定长缓冲，超长 pystray 是抛错不是截：写不下就从头贪心收名字、尾缀"…"
        long_names = ['m' * 40 + str(i) for i in range(10)]    # 41 字的名字 10 个：全拼出来远超 TIP_LIMIT
        conn = {'state': 'warn', 'broken': list(long_names)}
        t = self.make_tray(connection=lambda: (conn['state'], conn['broken']))
        t.refresh()
        self.assertEqual((t._icon.icon.fill, t._icon.icon_sets), (RED, 1))     # 图标照常换
        tip = t._icon.title
        self.assertLessEqual(len(tip), tray.TIP_LIMIT)
        self.assertTrue(tip.startswith(tray.WARN_TOOLTIP))
        self.assertTrue(tip.endswith('…'))
        self.assertEqual(tip, tray.WARN_TOOLTIP + '、'.join(long_names[:2]) + '…')   # 从头收：头两个放得下
        conn['broken'] = ['n' * (tray.TIP_LIMIT - len(tray.WARN_TOOLTIP))]     # 恰好放得下：不带"…"
        t.refresh()
        self.assertEqual(t._icon.title, tray.WARN_TOOLTIP + conn['broken'][0])
        self.assertEqual(t._icon.icon_sets, 1)                  # 还是 warn：只换文字不换图标

    def test_make_icons_draws_three_rounded_l_shapes(self):
        icons = tray.make_icons(self.pil.Image, self.pil.ImageDraw)
        self.assertEqual(set(icons), {'off', 'on', 'warn'})
        self.assertEqual([icons[s].fill for s in ('off', 'on', 'warn')], [GRAY, GREEN, RED])

    def test_menu_is_four_items_and_open_is_the_default(self):
        menu = self.make_tray()._icon.menu
        self.assertEqual(menu_texts(self.fake, menu), ['打开界面', '启动 router', '停止 router', '退出'])
        self.assertEqual([item.text for item in menu if item.default], ['打开界面'])

    def test_broken_heartbeat_counts_as_offline(self):
        # 图标跟 connection() 走：心跳文件坏了算不在线（灰 L），写出心跳就变绿
        store = Store(self.tmp)
        (self.tmp / 'router.heartbeat').write_text('[1]', encoding='utf-8')
        t = self.make_tray(connection=lambda: tray._connection(store))
        t.refresh()
        self.assertEqual(t._icon.icon_sets, 0)       # 还是灰的：没变不动图标
        store.write_heartbeat()
        t.refresh()
        self.assertEqual((t._icon.icon.fill, t._icon.title), (GREEN, 'link：router 在线'))

    def test_the_refresh_loop_follows_the_router_by_itself(self):
        state = {'conn': ('off', [])}
        t = self.make_tray(connection=lambda: state['conn'], poll=0.02)
        t._setup(t._icon)                              # pystray 起来之后调的那一段：图标显示出来、刷新循环开跑
        self.assertTrue(t._icon.visible)
        state['conn'] = ('on', [])
        self.assertTrue(_wait(lambda: t._icon.icon.fill == GREEN))   # 没人调 refresh：循环自己换的图标

    def test_click_opens_the_page_once_per_double_click(self):
        now = [100.0]
        t = self.make_tray(clock=lambda: now[0])
        t._icon()                                     # pystray 的 Windows 后端：每次左键抬起触发一次默认项
        self.open_browser.assert_called_once_with(URL)
        now[0] += 0.2                                 # 双击的第二下：相隔不到 0.5 秒，不开
        t._icon()
        self.assertEqual(self.open_browser.call_count, 1)
        now[0] = 100.5                                # 离上一次恰好 0.5 秒：不算连点，照开
        t._icon()
        self.assertEqual(self.open_browser.call_count, 2)

    def test_browser_not_opening_is_logged_without_the_token(self):
        cases = [({'return_value': False}, '没能打开浏览器，请从右键菜单再试"打开界面"'),
                 ({'side_effect': OSError('第一行\n第二行')},
                  '没能打开浏览器（OSError: 第一行 第二行），请从右键菜单再试"打开界面"')]
        for how, line in cases:
            with self.subTest(how=how):
                self.open_browser.reset_mock(return_value=True, side_effect=True)
                self.open_browser.configure_mock(**how)
                outcome, log = self._logged(self.make_tray()._icon)
                self.assertIsNone(outcome)            # 不抛：托盘照常跑
                self.assertEqual(log.count('\n'), 1, repr(log))     # 压成一行，带时刻
                self.assertIn(line, log)
                self.assertNotIn('test-token', log)   # 地址里有令牌，不进日志

    def test_menu_actions_run_in_background_and_refresh_the_icon(self):
        gate, entered = threading.Event(), threading.Event()
        state = {'conn': ('off', [])}

        def start():
            entered.set()
            gate.wait(5)
            state['conn'] = ('on', [])

        def stop():
            entered.set()
            gate.wait(5)
            state['conn'] = ('off', [])

        t = self.make_tray(connection=lambda: state['conn'], start=start, stop=stop)
        for text, color in (('启动 router', GREEN), ('停止 router', GRAY)):
            with self.subTest(text=text):
                entered.clear()
                gate.clear()
                began = time.monotonic()
                t._icon.choose(text)                  # 回调立刻返回：动作在后台线程里等
                self.assertLess(time.monotonic() - began, 1.0)
                self.assertTrue(entered.wait(5))
                self.assertEqual(t._icon.icon.fill, GRAY if color is GREEN else GREEN)   # 做完才刷新
                gate.set()
                self.assertTrue(_wait(lambda: t._icon.icon.fill == color))

    def test_tray_quit_with_live_sessions(self):
        confirm = mock.Mock(return_value=False)
        t = self.make_tray(confirm_quit=confirm)
        t._icon.choose(tray.MENU_QUIT)
        self.assertTrue(_wait(lambda: confirm.called))
        self.assertFalse(t._icon.stopped)
        confirm.return_value = True
        t._icon.choose(tray.MENU_QUIT)
        self.assertTrue(_wait(lambda: t._icon.stopped))

    def test_quit_stops_the_icon_without_touching_the_router(self):
        t = self.make_tray()
        t._icon.choose(tray.MENU_QUIT)
        self.assertTrue(_wait(lambda: t._icon.stopped))
        t._start.assert_not_called()
        t._stop.assert_not_called()

    def test_run_waits_for_an_action_still_in_flight(self):
        gate, entered, done = threading.Event(), threading.Event(), []

        def stop():
            entered.set()
            gate.wait(5)
            done.append(True)

        t = self.make_tray(stop=stop)

        def on_run(icon):
            icon.choose(tray.MENU_STOP)
            self.assertTrue(entered.wait(5))
            threading.Timer(0.3, gate.set).start()    # run() 等着的时候动作才做完
            icon.choose(tray.MENU_QUIT)

        self.fake.on_run = on_run
        t.run()
        self.assertEqual(done, [True])    # 没有"返回前等后台动作收尾"这一步，这里多半还是空的

    def test_real_pystray_and_pillow_accept_our_calls(self):
        # 替身与真库的漂移在这里露头：真的 PIL 画出 RGBA 图、真的 pystray 收得下菜单与图标，真的 Icon()
        # 也照样走到"打开界面"（只搭图标不 run：不起窗口）。没装就跳过——托盘是可选功能
        if self.real_libs is None:
            self.skipTest('这台机器上没装 pystray／Pillow')
        pystray, Image, ImageDraw = self.real_libs
        t = tray.Tray(self.real_libs, connection=lambda: ('off', []), url=URL, start=mock.Mock(), stop=mock.Mock())
        self.assertEqual([(i.mode, i.size) for i in t._icons.values()], [('RGBA', (64, 64))] * 3)
        self.assertEqual(menu_texts(pystray, t._icon.menu), ['打开界面', '启动 router', '停止 router', '退出'])
        self.assertEqual((t._icon.title, t._icon.visible), ('link：router 不在线', False))
        t._connection = lambda: ('on', [])
        t.refresh()                                   # 图标没显示：只换下图像，不碰托盘
        self.assertIs(t._icon.icon, t._icons['on'])
        self.assertEqual(t._icon.title, 'link：router 在线')
        t._icon()                                     # 真的 Icon.__call__：触发默认项
        self.open_browser.assert_called_once_with(URL)


class TestRun(_TrayCase):

    def test_run_serves_the_page_and_starts_the_router(self):
        seen, streams = {}, (sys.stdout, sys.stderr)

        def on_run(icon):
            server = self.servers[0]
            port = server.server_address[1]
            seen['page'] = self._get(port, '/')
            seen['state'] = self._get(port, '/api/state')[0]
            seen['look'] = (icon.visible, icon.title)
            self.assertIs(sys.stdout, sys.stderr)              # 标准输出与标准错误都接着日志
            print('界面服务的一行错', file=sys.stderr)

        self.assertEqual(self.run_tray(on_run), 0)
        server = self.servers[0]
        port = server.server_address[1]
        self.assertEqual((seen['page'][0], seen['state']), (200, 403))    # 页面在听；没带令牌照旧 403
        self.assertIn(b'<title>link</title>', seen['page'][1])
        self.assertEqual(seen['look'], (True, 'link：router 不在线'))
        self.assertEqual((sys.stdout, sys.stderr), streams)
        self.assertEqual(self.acquire.call_args.args, (self.root,))
        self.make_server.assert_called_once_with(self.root, port=0)
        self.assertEqual((self.resume.call_args.args, self.start_router.call_args.args),
                         ((server.store,), (server.store,)))
        self.assertEqual(server.socket.fileno(), -1)           # 界面服务收掉了
        self.stop_router.assert_not_called()                   # 退出不停 router
        self.open_browser.assert_not_called()                  # 启动不自动开浏览器：点托盘才开
        self.box.assert_not_called()
        log = self.log_text()
        for line in ('已启动：界面服务 http://127.0.0.1:%d（令牌只在本进程内存里），数据根 %s' % (port, self.root),
                     '启动 router：started', '界面服务的一行错', '已退出'):
            self.assertIn(line, log)

    def test_click_opens_the_real_page_and_the_token_never_reaches_the_disk(self):
        self.assertEqual(self.run_tray(lambda icon: icon()), 0)
        self.open_browser.assert_called_once_with(self.servers[0].url)
        hits = [p for p in self.root.rglob('*') if p.is_file() and TOKEN.encode() in p.read_bytes()]
        self.assertEqual(hits, [])                             # 令牌不写进任何文件——日志也不行
        self.assertNotIn('#token=', self.log_text())

    def test_native_tray_opens_workspace_without_legacy_resume(self):
        with mock.patch.dict('os.environ', LINK_WORKSPACE='1'), mock.patch('link.model_catalog.Catalog') as catalog:
            self.assertEqual(self.run_tray(), 0)
        catalog.return_value.start.assert_called_once_with()
        self.open_browser.assert_called_once_with(self.servers[0].workspace_url)
        self.resume.assert_not_called()
        self.assertNotIn('#token=', self.log_text())

    def test_resumed_work_is_named_in_the_log(self):
        self.resume.return_value = ['r-1', 'r-2']
        self.assertEqual(self.run_tray(), 0)
        self.assertIn('；续做：r-1，r-2', self.log_text())

    def test_run_passes_an_explicit_port(self):
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        self.assertEqual(self.run_tray(port=port), 0)
        self.make_server.assert_called_once_with(self.root, port=port)
        self.assertEqual(self.servers[0].server_address[1], port)

    def test_bad_ports_are_refused_like_link_ui(self):
        for port in (-1, 99999, 80):
            with self.subTest(port=port):
                rc, err = self._logged(lambda: tray.run(self.root, port=port))
                self.assertEqual(rc, 1)
                self.box.assert_called_with(ui.port_problem(port))
                self.assertIn(ui.port_problem(port), err)    # 日志还没起来：原因退回标准错误，终端里也看得见
                self.assertFalse(self.root.exists())         # 校验在起服务、建目录之前
        self.assertEqual(self.box.call_count, 3)
        self.make_server.assert_not_called()

    def test_second_launch_on_the_same_data_root_is_refused(self):
        self.acquire.return_value = False
        rc, err = self._logged(lambda: tray.run(self.root))
        self.assertEqual(rc, 1)
        message = 'link 托盘已经在运行（数据根 %s）。' % self.root
        self.box.assert_called_once_with(message)
        self.assertIn(message, err)                  # 日志还没起：标准错误上也有一行
        self.assertIn(message, self.log_text())      # 那个数据根上有托盘在跑：tray.log 里也补得进
        self.make_server.assert_not_called()
        self.assertEqual(sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob('*')),
                         ['log', 'log/tray.log'])    # 除了这一行日志，什么都没建

    def test_missing_pystray_is_reported_with_an_install_hint(self):
        with mock.patch.dict(sys.modules, {'pystray': None}):
            self.assertEqual(tray.run(self.root), 1)
        self.box.assert_called_once_with(
            '没有装 pystray。请在终端执行：\n"%s" -m pip install pystray' % tray._console_python())
        self.make_server.assert_not_called()

    def test_port_in_use_is_reported(self):
        with socket.socket() as blocker:
            blocker.bind(('127.0.0.1', 0))
            blocker.listen()
            port = blocker.getsockname()[1]
            self.assertEqual(tray.run(self.root, port=port), 1)
        self.box.assert_called_once()
        self.assertIn('界面服务起不来（端口可能已被占用，换一个端口再试）：', self.box.call_args.args[0])
        self.open_browser.assert_not_called()
        self.assertIn('界面服务起不来', self.log_text())

    def test_unwritable_log_is_reported(self):
        self.root.mkdir()
        (self.root / 'log').write_text('占着这个名字的是一个文件', encoding='utf-8')
        rc, err = self._logged(lambda: tray.run(self.root))
        self.assertEqual(rc, 1)
        self.box.assert_called_once()
        self.assertIn('起不了运行日志 %s：' % (self.root / 'log' / 'tray.log'), self.box.call_args.args[0])
        self.assertIn('起不了运行日志', err)
        self.make_server.assert_not_called()

    def test_a_broken_tray_closes_the_page_and_exits_hard(self):
        self.fake.run_error = RuntimeError('托盘坏了')
        with mock.patch('os._exit', side_effect=SystemExit(1)) as hard_exit:
            with self.assertRaises(SystemExit):
                tray.run(self.root)
        hard_exit.assert_called_once_with(1)
        self.assertEqual(self.servers[0].socket.fileno(), -1)    # 界面服务先收掉
        self.box.assert_called_once_with('托盘启动失败，详情见 log\\tray.log。')
        log = self.log_text()
        self.assertIn('托盘出了错：', log)
        self.assertIn('RuntimeError: 托盘坏了', log)

    def test_a_failure_in_the_middle_of_serving_is_logged_in_full(self):
        # _serve 中段（续做、装配托盘）出的意外：弹窗兜底之外，整段 traceback 也要进 tray.log
        # ——"详情见 log\tray.log"这句话在这种路径上也要成立
        self.resume.side_effect = RuntimeError('续做炸了')
        rc, err = self._logged(lambda: tray.run(self.root))
        self.assertEqual(rc, 1)
        self.box.assert_called_once_with('启动失败：RuntimeError: 续做炸了')
        log = self.log_text()
        self.assertIn('Traceback', log)
        self.assertIn('RuntimeError: 续做炸了', log)
