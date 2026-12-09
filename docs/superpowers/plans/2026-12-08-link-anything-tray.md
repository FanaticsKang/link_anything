# link_anything 托盘常驻 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 link_anything 做成双击启动的常驻程序——`start.cmd` 用 pythonw 无窗口拉起，右下角出现托盘图标，点托盘在默认浏览器里打开现有的界面（通讯录、工作流、桥接，真实数据）。

**Architecture:** 新模块 `link/tray.py`（入口 `link tray`）在一个进程里跑现有的界面服务（`ui.make_server`：端口自动挑、令牌只存内存），图标用 pystray（只在启动时才 import）；router 仍是独立的后台进程，启停走网页那两个按钮背后的 `ops.start_router`／`ops.stop_router`；退出只收托盘和界面服务。`link install` 把 `start.cmd` 一并带进安装目录——真实网络跑在那里。

**Tech Stack:** Python 3.12 标准库＋pystray／Pillow（可选依赖，已装在 Python312）；`unittest`（本机没有 pytest）。

**Spec:** docs/superpowers/specs/2026-12-08-link-anything-tray-design.md（与本计划一起进分支；动手前先读它的 §4 与 §8）

**代码块的标注**：每个代码块首行写着"文件＋怎么办"——`新建`（建这个文件，内容就是这一块）、`追加`（接在文件末尾，中间空两行）、`原文`（在文件里恰好出现一次，找得到才动）与紧跟着的`改成`（把它换成这一块）。照做的人按标注做；这些标注也让计划能被脚本逐块核对（写计划时已经这样重建、逐任务跑过一遍"先红后绿"）。

## Global Constraints

- **测试命令**：单模块 `python -m unittest tests.test_tray -v`；按名筛 `python -m unittest tests.test_ui -k port_problem -v`；全量 `python -m unittest discover -s tests -t .`。本机没有 pytest。解释器是 `C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe`（pystray／Pillow 装在它里面；PATH 上排第一的 `pythonw` 是 conda 的 develop 环境，不是它）。
- **基线**：`main@845f412` 全量 `Ran 1058 tests … OK`（2026-12-08 在仓库外副本上实跑，约 6 分 15 秒）。
- **环境**：本机常驻 Clash 代理——回环 HTTP 一律用 `http.client` 直连（夹具的 `_get` 就是），不用裸 `urlopen`。实现者在 zcode 会话里，环境带 `ZCODE_SESSION_ID`：操作者命令会被防线拒绝（退出 2），测试里显式去掉它（`tests/test_cli.py` 的 `_run` 已经这么做）；**生产代码不去**。
- **纯标准库**：`link/` 里不许新增顶层第三方 import；pystray、Pillow 只在 `link/tray.py` 的 `_load_tray_libs` 里 import。`link.tray` 不进 `sync.LINK_MODULES`，也不被任何模块在顶层 import（只有 `cli._cmd_tray` 在函数里 import 它）。
- **令牌不落盘**：日志、弹窗、任何文件里都不许出现带令牌的地址（`server.url`）。托盘的日志只记端口。
- **不动的东西**：`link/static/*`、`router.py`、`ops.py`、`store.py`、`sync.py` 一行不改；`link ui` 的可见行为一字不变（Task 1 只是把校验抽成函数，输出逐字不变）。
- **用户的重构规则**：对既有文件的修改都是小改（远不到一半），不触发"备份后整体重写"；往新模块 `link/tray.py` 里追加函数是新增，不是改既有行——不要整体重写它。
- **mock 的断言**：补丁一律 `start()`＋`addCleanup(stop)`（夹具的 `_start`），或在 `with … as x:` 块内断言；出了 with 块再读 `call_count` 是 `AttributeError`。
- **提交**：每个任务收尾提交一次，都在功能分支 `tray` 上；不推送。提交说明照仓库惯例：`类型(范围)：中文一句话`。
- **Windows 上的实测事实**（写计划时验过，照用即可）：命名互斥体只许一个部件（`Local\<名字>`），名字里带反斜杠路径时 `CreateMutexW` 报 3；pystray 的 Windows 后端每次左键抬起都触发默认项；pystray `Icon.run()` 拉的 setup 线程不是守护线程；cmd 按系统代码页读批处理文件，所以 `start.cmd` 只许 ASCII。
- **中文标点**：正文与注释用全角"，"。

## 开始之前（开工准备，不单独成任务）

1. 按用户 2026-12-09 的指示**不开工作树**：在主检出切分支 `tray`（基点 `main@845f412`），完成后并回 `main`。主检出里与本次无关的未跟踪文件（`.zcode/`、`bubble_sort.*`、`docs/architecture.*`、另一份 spec）不许进任何提交——`git add` 只点名本任务的文件。
2. spec 与本计划此刻在主检出里、未提交：把它们拷进工作树的 `docs/superpowers/specs/` 与 `docs/superpowers/plans/`，单独提交一次：`docs(tray): 托盘常驻的设计与实施计划`。
3. 在工作树里跑一遍全量，确认基线：`Ran 1058 tests … OK`。不是全绿先停下报告，不要往下做。
4. **会话里不许起真的**（点名到函数）：不要调 `ui.run()`、`tray.run()` 的真实现去起服务或托盘——会开浏览器、弹窗、起 router。单元测试里它们全被替身和 mock 顶住；真实进程冒烟只在 Task 6 由脚本用干净环境跑。

---

### Task 1: 端口校验抽成一条规则（`ui.port_problem`）

`link tray` 与 `link ui` 要同一套端口规则。先把 `ui.run` 里内联的两段校验抽成函数，输出一字不变。

**Files:**
- Modify: `link/ui.py:1530-1543`（`run` 的开头）
- Test: `tests/test_ui.py`（`test_run_rejects_out_of_range_and_port_80` 之后）

**Interfaces:**
- Produces: `ui.port_problem(port) -> str | None`——合法返回 `None`；不合法返回一句以 `错误：--port` 开头的原因（Task 4 的 `tray._run` 拿它弹窗）。

- [ ] **Step 1: 写失败的测试**——`tests/test_ui.py`，在 `test_run_rejects_out_of_range_and_port_80` 的末尾之后加一个用例

```python tests/test_ui.py 原文
                self.assertEqual(err.getvalue().count('\n'), 1, repr(err.getvalue()))
                self.assertIn(reason, err.getvalue())

    def test_run_warns_when_browser_does_not_open(self):
```

```python tests/test_ui.py 改成
                self.assertEqual(err.getvalue().count('\n'), 1, repr(err.getvalue()))
                self.assertIn(reason, err.getvalue())

    def test_port_problem_is_one_rule_for_ui_and_tray(self):
        # link ui 与 link tray 共用这一条：合法是 None；不合法给一句以"错误：--port"开头的原因
        self.assertIsNone(ui.port_problem(0))
        self.assertIsNone(ui.port_problem(8765))
        for port, reason in ((-1, '65535'), (99999, '65535'), ('8765', '65535'), (True, '65535'), (80, 'Host')):
            with self.subTest(port=port):
                problem = ui.port_problem(port)
                self.assertTrue(problem.startswith('错误：--port'), repr(problem))
                self.assertIn(reason, problem)

    def test_run_warns_when_browser_does_not_open(self):
```

- [ ] **Step 2: 跑它，确认是红的**

Run: `python -m unittest tests.test_ui -k port_problem`
Expected: `Ran 2 tests … FAILED (errors=2)`——两条都是它：这个用例加在 `_ServerTest` 里，它的子类 `TestHarnessRoutes` 连测试方法一起继承，所以跑两遍（邻居 `test_run_rejects_out_of_range_and_port_80` 也是这样）。两条的错都是 `AttributeError: module 'link.ui' has no attribute 'port_problem'`

- [ ] **Step 3: 实现**——`link/ui.py`，`port_problem` 放在 `make_server` 与 `run` 之间，`run` 的开头改成调它

```python link/ui.py 原文
def run(data_root, port=0):
    """`link ui` 的入口：起服务，打印一行地址并打开浏览器，服务到 Ctrl+C；返回退出码。

    端口不合法（不是 int、不在 0 到 65535 之间、或是 80）：往 stderr 报一句原因，不起服务、不开浏览器，返回 1。
    起服务出错（多半是 --port 指定的端口已被占用，也可能是数据目录建不了）：往 stderr 报一句
    （带系统给出的原因）、不开浏览器，返回 1。浏览器没能打开只往 stderr 留一行（地址已经打印过），照常服务。"""
    if type(port) is not int or not 0 <= port <= 65535:
        print('错误：--port 必须是 0 到 65535 之间的整数（0 表示自动挑一个空闲端口），收到的是 %r' % (port,),
              file=sys.stderr)
        return 1
    if port == 80:
        print('错误：--port 不能用 80：浏览器对 80 端口发的 Host 头不带端口号，界面服务的 Host 校验会拒绝所有请求，'
              '请换一个端口', file=sys.stderr)
        return 1
    try:
```

```python link/ui.py 改成
def port_problem(port):
    """端口不合法时返回一句原因（run 与 link tray 共用这一套规则），合法返回 None。
    不合法：不是 int（bool 也算）、不在 0 到 65535 之间、或是 80——越界的端口会从 bind() 抛 OverflowError；
    80 端口上浏览器发的 Host 头不带端口号，界面服务的 Host 校验会拒绝所有请求。所以都要在起服务之前拦。"""
    if type(port) is not int or not 0 <= port <= 65535:
        return '错误：--port 必须是 0 到 65535 之间的整数（0 表示自动挑一个空闲端口），收到的是 %r' % (port,)
    if port == 80:
        return ('错误：--port 不能用 80：浏览器对 80 端口发的 Host 头不带端口号，界面服务的 Host 校验会拒绝所有请求，'
                '请换一个端口')
    return None


def run(data_root, port=0):
    """`link ui` 的入口：起服务，打印一行地址并打开浏览器，服务到 Ctrl+C；返回退出码。

    端口不合法（不是 int、不在 0 到 65535 之间、或是 80，见 port_problem）：往 stderr 报一句原因，
    不起服务、不开浏览器，返回 1。
    起服务出错（多半是 --port 指定的端口已被占用，也可能是数据目录建不了）：往 stderr 报一句
    （带系统给出的原因）、不开浏览器，返回 1。浏览器没能打开只往 stderr 留一行（地址已经打印过），照常服务。"""
    problem = port_problem(port)
    if problem is not None:
        print(problem, file=sys.stderr)
        return 1
    try:
```

- [ ] **Step 4: 跑测试，确认是绿的**

Run: `python -m unittest tests.test_ui -k port_problem -k run_rejects -v`
Expected: `Ran 4 tests … OK`——新用例与既有的 `test_run_rejects_out_of_range_and_port_80` 各跑两遍（见 Step 2）；后者钉着 `link ui` 的输出一字不变

Run: `python -m unittest tests.test_ui`
Expected: `Ran 232 tests … OK`（基线 230，新用例跑两遍）

- [ ] **Step 5: 提交**

```bash
git add link/ui.py tests/test_ui.py
git commit -m "refactor(ui): 端口校验抽成 port_problem——link ui 与 link tray 共用一条规则，输出一字不变"
```

**评审关注**：`ui.run` 对三种坏端口的输出逐字不变（既有用例钉着）；`port_problem` 只认 `type(port) is int`——`True`、`'8765'` 都拒。

---

### Task 2: `link/tray.py` 的地基——日志、弹窗、互斥体、装库，与测试夹具

新模块的前半段：不碰界面服务、不碰 pystray 的那些小件。同一步把 `tests/test_tray.py` 的夹具搭齐（替身、补丁、小工具），后面的任务只往里加用例。

**Files:**
- Create: `link/tray.py`
- Create: `tests/test_tray.py`

**Interfaces:**
- Produces（后面的任务与测试都用这些名字）：
  - `tray.fatal(message, root=None) -> int`：日志留一行（给了 `root` 就先尽量补写进 `<root>/log/tray.log`）、弹窗，返回 1。
  - `tray._open_log(root) -> TextIO`、`tray._stdio(stream)`（上下文管理器，把 `sys.stdout`／`sys.stderr` 指到流、离开时换回）、`tray._log(message)`、`tray._line(message)`、`tray._brief(exc)`。
  - `tray._acquire_singleton(root) -> bool`（同一个数据根只许一个托盘进程）、`tray._alive(store) -> bool`、`tray._load_tray_libs() -> (pystray, PIL.Image, PIL.ImageDraw)`、`tray._console_python() -> Path`、`tray.make_icons(Image, ImageDraw) -> dict`（键 `'on'`／`'off'`）。
  - 常量 `APP_TITLE`、`LOG_NAME`、`POLL`、`DOUBLE_CLICK`、`JOIN_WAIT`、`COLORS`、`TOOLTIP`、`MENU_OPEN`／`MENU_START`／`MENU_STOP`／`MENU_QUIT`。
  - 测试侧：`_TrayCase`（夹具）、`FakePyStray`、`FakePil`、`menu_texts(pystray, menu)`、`_wait(predicate, timeout=5.0)`、`_real_libs()`、常量 `TOKEN`／`URL`／`GREEN`／`GRAY`。

- [ ] **Step 1: 写失败的测试**——新建 `tests/test_tray.py`

```python tests/test_tray.py 新建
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
```

- [ ] **Step 2: 跑它，确认是红的**

Run: `python -m unittest tests.test_tray`
Expected: 整个模块加载不了——`ImportError: cannot import name 'tray' from 'link'`，9 个用例一个没跑

- [ ] **Step 3: 实现**——新建 `link/tray.py`

```python link/tray.py 新建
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
```

- [ ] **Step 4: 跑测试，确认是绿的**

Run: `python -m unittest tests.test_tray -v`
Expected: `Ran 9 tests … OK`（9 条都在 `TestHelpers` 里）

- [ ] **Step 5: 提交**

```bash
git add link/tray.py tests/test_tray.py
git commit -m "feat(tray): 托盘模块的地基——日志、弹窗、互斥体、装库（pystray 只在启动时才加载）"
```

**评审关注**：`link/tray.py` 顶层只有标准库与 `link.ops`／`link.ui`；`test_the_remote_module_list_still_imports_without_pystray` 钉住"对面没有 pystray 也照旧"；`fatal` 不带 `root` 时不建任何文件。

---

### Task 3: `RouterControl` 与 `Tray`——router 启停、图标、菜单、点击

两个类：`RouterControl` 管怎么启停 router（调网页按钮背后的那两个函数、写日志），`Tray` 管显示什么、点了调谁。

**Files:**
- Modify: `link/tray.py`（末尾追加）
- Modify: `tests/test_tray.py`（末尾追加）

**Interfaces:**
- Consumes: Task 2 的 `_log`、`make_icons`、`_brief` 与各常量。
- Produces:
  - `tray.RouterControl(server)`：`.start() -> str`（持 `server.start_lock` 调 `ops.start_router`，返回它的结果；出错返回 `'error'`）、`.stop() -> str`。
  - `tray.Tray(libs, *, alive, url, start, stop, clock=time.monotonic, poll=POLL)`：`.run()`（阻塞到"退出"，返回前等在途的后台动作）、`.background(work)`、`.refresh()`；`._icon` 是 pystray 的 `Icon`。

- [ ] **Step 1: 写失败的测试**——在 `tests/test_tray.py` 末尾追加

```python tests/test_tray.py 追加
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
        state = {'on': False}
        t = self.make_tray(alive=lambda: state['on'])
        icon = t._icon
        self.assertIs(icon, self.fake.last)
        self.assertEqual((icon.icon.fill, icon.title, icon.icon_sets), (GRAY, 'link：router 不在线', 0))
        t.refresh()                                  # 还是不在线：没变不动图标
        self.assertEqual(icon.icon_sets, 0)
        state['on'] = True
        t.refresh()
        self.assertEqual((icon.icon.fill, icon.title, icon.icon_sets), (GREEN, 'link：router 在线', 1))
        t.refresh()                                  # 还是在线：不重设
        self.assertEqual(icon.icon_sets, 1)
        state['on'] = False
        t.refresh()
        self.assertEqual((icon.icon.fill, icon.title, icon.icon_sets), (GRAY, 'link：router 不在线', 2))

    def test_menu_is_four_items_and_open_is_the_default(self):
        menu = self.make_tray()._icon.menu
        self.assertEqual(menu_texts(self.fake, menu), ['打开界面', '启动 router', '停止 router', '退出'])
        self.assertEqual([item.text for item in menu if item.default], ['打开界面'])

    def test_broken_heartbeat_counts_as_offline(self):
        # 图标跟 alive() 走：心跳文件坏了算不在线（灰点），写出心跳就变绿
        store = Store(self.tmp)
        (self.tmp / 'router.heartbeat').write_text('[1]', encoding='utf-8')
        t = self.make_tray(alive=lambda: tray._alive(store))
        t.refresh()
        self.assertEqual(t._icon.icon_sets, 0)       # 还是灰的：没变不动图标
        store.write_heartbeat()
        t.refresh()
        self.assertEqual((t._icon.icon.fill, t._icon.title), (GREEN, 'link：router 在线'))

    def test_the_refresh_loop_follows_the_router_by_itself(self):
        state = {'on': False}
        t = self.make_tray(alive=lambda: state['on'], poll=0.02)
        t._setup(t._icon)                              # pystray 起来之后调的那一段：图标显示出来、刷新循环开跑
        self.assertTrue(t._icon.visible)
        state['on'] = True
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
        state = {'on': False}

        def start():
            entered.set()
            gate.wait(5)
            state['on'] = True

        def stop():
            entered.set()
            gate.wait(5)
            state['on'] = False

        t = self.make_tray(alive=lambda: state['on'], start=start, stop=stop)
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
        t = tray.Tray(self.real_libs, alive=lambda: False, url=URL, start=mock.Mock(), stop=mock.Mock())
        self.assertEqual([(i.mode, i.size) for i in t._icons.values()], [('RGBA', (64, 64))] * 2)
        self.assertEqual(menu_texts(pystray, t._icon.menu), ['打开界面', '启动 router', '停止 router', '退出'])
        self.assertEqual((t._icon.title, t._icon.visible), ('link：router 不在线', False))
        t._alive = lambda: True
        t.refresh()                                   # 图标没显示：只换下图像，不碰托盘
        self.assertIs(t._icon.icon, t._icons['on'])
        self.assertEqual(t._icon.title, 'link：router 在线')
        t._icon()                                     # 真的 Icon.__call__：触发默认项
        self.open_browser.assert_called_once_with(URL)
```

- [ ] **Step 2: 跑它，确认是红的**

Run: `python -m unittest tests.test_tray`
Expected: `Ran 23 tests … FAILED (errors=15)`，`TestHelpers` 的 9 条照过；新增 14 条全 ERROR——`AttributeError: module 'link.tray' has no attribute 'RouterControl'`（`TestRouterControl` 的 4 条）、`no attribute 'Tray'`（`TestTrayIcon` 的 10 条；其中一条带两个子用例，所以是 11 个）

- [ ] **Step 3: 实现**——在 `link/tray.py` 末尾追加

```python link/tray.py 追加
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
    """托盘的可见部分：一个图标（按 alive() 变色）、四项菜单（动作转给 start／stop，"退出"停图标）。
    怎么起服务、怎么启停 router 都不在这里——这里只管显示什么、点了调谁。"""

    def __init__(self, libs, *, alive, url, start, stop, clock=time.monotonic, poll=POLL):
        pystray, Image, ImageDraw = libs
        self._alive, self._url, self._start, self._stop = alive, url, start, stop
        self._clock, self._poll = clock, poll
        self._icons = make_icons(Image, ImageDraw)
        self._state = 'off'             # 上一次刷出来的 router 状态：图标一出来就是灰的；没变不动图标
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
                pystray.MenuItem(MENU_QUIT, lambda icon, item: self.background(self._icon.stop)),
            ))

    def run(self) -> None:
        """阻塞到用户点"退出"；必须在主线程调用（pystray 的要求）。返回前等在途的后台动作收尾——
        它们正在写的日志行要落盘，之后调用方才会关掉日志。"""
        try:
            self._icon.run(setup=self._setup)
        finally:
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
        """按 alive() 的最新结果换图标与悬停文字；状态没变不动图标。"""
        with self._refresh_lock:
            state = 'on' if self._alive() else 'off'
            if state == self._state:
                return
            self._state = state
            self._icon.icon = self._icons[state]
            self._icon.title = TOOLTIP[state]

    def _setup(self, icon) -> None:
        icon.visible = True
        self.refresh()
        threading.Thread(target=self._refresh_loop, daemon=True, name='link-tray-refresh').start()

    def _refresh_loop(self) -> None:
        while True:
            time.sleep(self._poll)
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
```

- [ ] **Step 4: 跑测试，确认是绿的**

Run: `python -m unittest tests.test_tray -v`
Expected: `Ran 23 tests … OK`（这台机器上 `test_real_pystray_and_pillow_accept_our_calls` 真跑、不跳过）

- [ ] **Step 5: 提交**

```bash
git add link/tray.py tests/test_tray.py
git commit -m "feat(tray): RouterControl 与 Tray——启停 router 走网页按钮背后那两个函数，图标与菜单四项"
```

**评审关注**：菜单动作必须在后台线程（`background`），回调里不许等；`_open` 的日志不许带地址；`test_run_waits_for_an_action_still_in_flight` 把 `Tray.run` 里的 `finally` 一段删掉会红。

---

### Task 4: `run()`——启动序列与致命错

把前两个任务的东西按 spec §4.3 的顺序装起来：端口校验 → 重复启动检测 → 起日志 → 装库 → 起界面服务 → 起托盘（启动时顺带拉 router）→ 阻塞到"退出"。

**Files:**
- Modify: `link/tray.py`（末尾追加）
- Modify: `tests/test_tray.py`（末尾追加）

**Interfaces:**
- Consumes: Task 1 的 `ui.port_problem`；Task 2 的全部小件；Task 3 的 `RouterControl`、`Tray`；既有的 `ui.make_server`、`flows.resume`。
- Produces: `tray.run(data_root, port=0) -> int`——Task 5 的 `cli._cmd_tray` 调它。

- [ ] **Step 1: 写失败的测试**——在 `tests/test_tray.py` 末尾追加

```python tests/test_tray.py 追加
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
```

- [ ] **Step 2: 跑它，确认是红的**

Run: `python -m unittest tests.test_tray`
Expected: `Ran 33 tests … FAILED (errors=12, failures=1)`——前 23 条照过。新增 10 条全红：每个用例（带子用例的每个子用例）报 `AttributeError: module 'link.tray' has no attribute 'run'`，共 12 个 ERROR；`test_bad_ports_are_refused_like_link_ui` 的三个子用例之外另有收尾断言的一条 `AssertionError: 0 != 3`

- [ ] **Step 3: 实现**——在 `link/tray.py` 末尾追加

```python link/tray.py 追加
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
    from link import flows   # 函数内 import（同 ui.run：flows 的函数里 import ops，顶层互 import 会成环）
    rids = flows.resume(server.store)
    _log('已启动：界面服务 http://%s:%d（令牌只在本进程内存里），数据根 %s%s' % (
        ui.HOST, server.server_address[1], root, '；续做：%s' % '，'.join(rids) if rids else ''))
    control = RouterControl(server)
    tray = Tray(libs, alive=lambda: _alive(server.store), url=server.url,
                start=control.start, stop=control.stop)
    tray.background(control.start)      # 启动时 router 不在线就拉起：放后台，不挡图标出现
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
```

- [ ] **Step 4: 跑测试，确认是绿的**

Run: `python -m unittest tests.test_tray -v`
Expected: `Ran 33 tests … OK`

- [ ] **Step 5: 提交**

```bash
git add link/tray.py tests/test_tray.py
git commit -m "feat(tray): run() 的启动序列——校验、重复启动检测、日志、界面服务、托盘与致命错的弹窗"
```

**评审关注**：spec §4.3 的九步每一步都有用例名对得上（重复启动、日志起不来、没装 pystray、端口被占、端口不合法、托盘出错强制退出）；令牌不进任何文件（`test_click_opens_the_real_page_and_the_token_never_reaches_the_disk`）；`on_run` 里的断言失败先存后抛，不然会被 `_serve` 当"托盘出错"收走。

---

### Task 5: 接线——`link tray` 子命令、`start.cmd`、`install` 带上启动器

三处小改把托盘接到人手上：`cli.py` 加操作者子命令 `tray`（自动过操作者防线）；根目录加双击启动的 `start.cmd`；`link install` 把它带进安装目录。

**Files:**
- Modify: `link/cli.py`（模块 docstring、`main` 里的子解析器／`operator_cmds`／分发、`_cmd_ui` 之后）
- Create: `start.cmd`（仓库根目录）
- Modify: `link/remote.py:32`、`link/remote.py:79-87`
- Test: `tests/test_cli.py`（`TestCliUi` 末尾）、`tests/test_remote.py`（`TestInstall` 里）

**Interfaces:**
- Consumes: Task 4 的 `tray.run(data_root, port)`。
- Produces: `cli._cmd_tray(args)`；`remote.LAUNCHER`、`remote.install_launcher(dest, source=None) -> bool`。

- [ ] **Step 1: 写失败的测试**

`tests/test_cli.py`，`TestCliUi` 的末尾（`test_ui_help_does_not_say_read_only` 之后、`class TestCliProjects` 之前）：

```python tests/test_cli.py 原文
        self.assertIn('打开可视化界面', out)
        self.assertNotIn('只看', out)


class TestCliProjects(_CliTestBase):
```

```python tests/test_cli.py 改成
        self.assertIn('打开可视化界面', out)
        self.assertNotIn('只看', out)

    # ---- tray（托盘常驻：操作者命令，与 ui 同一道防线）----

    def test_tray_refused_in_session(self):
        with mock.patch('link.tray.run') as run:
            rc, out, err = self._run(['tray'], sid='sid-A')
        self.assertEqual(rc, 2)
        self.assertIn('操作者命令', err)
        run.assert_not_called()

    def test_tray_passes_data_root_and_port(self):
        with mock.patch('link.tray.run', return_value=0) as run:
            rc, out, _ = self._run(['tray'], sid=None)
            self.assertEqual((rc, run.call_args.kwargs), (0, {'data_root': self.tmp, 'port': 0}))
            rc, out, _ = self._run(['tray', '--port', '8788'], sid=None)
            self.assertEqual((rc, run.call_args.kwargs), (0, {'data_root': self.tmp, 'port': 8788}))

    def test_tray_exit_code_follows_run(self):
        with mock.patch('link.tray.run', return_value=1):
            rc, out, _ = self._run(['tray'], sid=None)
        self.assertEqual(rc, 1)

    def test_tray_script_invocation_by_absolute_path(self):
        # 真实调用形状：start.cmd 就是拿绝对路径直调 cli.py（pythonw 没有控制台）；会话内必须被拒绝，
        # 而不是真的起一个托盘——防线一旦回归，子进程会常驻，用超时抓它
        cli = Path(__file__).resolve().parent.parent / 'link' / 'cli.py'
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.tmp)
        env['ZCODE_SESSION_ID'] = 'sid-A'
        try:
            r = subprocess.run([sys.executable, str(cli), 'tray'], capture_output=True, env=env,
                               encoding='utf-8', timeout=30)
        except subprocess.TimeoutExpired:
            self.fail('会话内的 tray 没被拒绝：子进程没有退出')
        self.assertEqual(r.returncode, 2)
        self.assertIn('操作者命令', r.stderr)

    def test_tray_help_lists_the_command(self):
        # 子命令的 help 字符串只在主命令的 --help 里渲染（ui --help 只列用法与选项），所以打主命令
        rc, out, _err = self._run(['--help'], sid=None)
        self.assertEqual(rc, 0)
        self.assertIn('托盘常驻', out)


class TestCliProjects(_CliTestBase):
```

`tests/test_remote.py`，`TestInstall` 里 `test_install_never_echoes_config` 之后：

```python tests/test_remote.py 原文
    def test_install_never_echoes_config(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            remote.install_local(self.cfg)
        self.assertNotIn('SECRET', out.getvalue())
```

```python tests/test_remote.py 改成
    def test_install_never_echoes_config(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            remote.install_local(self.cfg)
        self.assertNotIn('SECRET', out.getvalue())

    def test_install_local_brings_the_launcher(self):
        # 托盘常驻：install 把项目根下的 start.cmd 一并带到安装目录根下，字节照搬
        remote.install_local(self.cfg)
        source = Path(remote.__file__).resolve().parent.parent / remote.LAUNCHER
        self.assertEqual((self.home / remote.LAUNCHER).read_bytes(), source.read_bytes())

    def test_install_launcher_without_a_launcher_in_the_source(self):
        # 源目录根下没有 start.cmd（对面的部署包、测试夹具可能只有 link/）：不拷也不报错
        self.assertFalse(remote.install_launcher(self.home, source=self.tmp))
        self.assertFalse((self.home / remote.LAUNCHER).exists())
        (self.tmp / remote.LAUNCHER).write_bytes(b'@echo off\r\n')
        self.assertTrue(remote.install_launcher(self.home, source=self.tmp))
        self.assertEqual((self.home / remote.LAUNCHER).read_bytes(), b'@echo off\r\n')

    def test_install_launcher_copy_failure_is_not_swallowed(self):
        # 拷不动原样抛出，不吞：拷失败要让装的人看见（它排在 hooks on 之后，不影响前三步）
        (self.tmp / remote.LAUNCHER).write_bytes(b'@echo off\r\n')
        with mock.patch('shutil.copyfile', side_effect=OSError('盘满了')):
            with self.assertRaises(OSError):
                remote.install_launcher(self.home, source=self.tmp)

    def test_start_cmd_is_the_four_line_launcher(self):
        # 双击启动的批处理：纯 ASCII（cmd 按系统代码页读文件）、恰好四行、进到自己所在的目录、
        # 用写死的 pythonw 绝对路径直调 %~dp0link\cli.py tray——PATH 上排第一的 pythonw 不一定是装了
        # pystray 的那个；cli.py 用绝对路径，进程表里才分得清哪个托盘是哪份代码的
        raw = (Path(remote.__file__).resolve().parent.parent / remote.LAUNCHER).read_bytes()
        self.assertTrue(raw.isascii(), raw)
        self.assertEqual(raw.decode('ascii').splitlines(), [
            '@echo off',
            'rem Start the link_anything tray hidden (pythonw, no console window). Double-click this file.',
            'cd /d "%~dp0"',
            'start "" "C:\\Users\\kang\\AppData\\Local\\Programs\\Python\\Python312\\pythonw.exe" '
            '"%~dp0link\\cli.py" tray'])
```

- [ ] **Step 2: 跑它们，确认是红的**

Run: `python -m unittest tests.test_cli -k tray`
Expected: `Ran 5 tests … FAILED (failures=4, errors=1)`——argparse 还不认识这个子命令（`invalid choice: 'tray'`）：退出码是 2，但 stderr 里没有"操作者命令"；`test_tray_passes_data_root_and_port` 是 ERROR（`run` 没被调，`call_args` 是 `None`）

Run: `python -m unittest tests.test_remote -k launcher -k start_cmd`
Expected: `Ran 4 tests … FAILED (errors=4)`——`AttributeError: module 'link.remote' has no attribute 'LAUNCHER'`（三条）、`no attribute 'install_launcher'`（一条）

- [ ] **Step 3: 实现**

① `link/cli.py` 四处。模块 docstring 的操作者清单：

```python link/cli.py 原文
操作者侧（agents / connect / disconnect / graph / status / serve / install / hooks / doorkeeper / ui / bridge）、
```

```python link/cli.py 改成
操作者侧（agents / connect / disconnect / graph / status / serve / install / hooks / doorkeeper / ui / bridge / tray）、
```

② 子解析器（`ui` 的后面）：

```python link/cli.py 原文
    u = sub.add_parser('ui', help='（操作者）打开可视化界面')
    u.add_argument('--port', type=int, default=0, help='省略时自动挑一个空闲端口')
```

```python link/cli.py 改成
    u = sub.add_parser('ui', help='（操作者）打开可视化界面')
    u.add_argument('--port', type=int, default=0, help='省略时自动挑一个空闲端口')
    t = sub.add_parser('tray', help='（操作者）托盘常驻：托盘图标＋界面服务，跑到点"退出"'
                                    '（双击 start.cmd 走的就是它）')
    t.add_argument('--port', type=int, default=0, help='省略时自动挑一个空闲端口')
```

③ 操作者名单：

```python link/cli.py 原文
    operator_cmds = ('agents', 'connect', 'disconnect', 'graph',
                     'status', 'serve', 'install', 'hooks', 'doorkeeper', 'ui', 'bridge')
```

```python link/cli.py 改成
    operator_cmds = ('agents', 'connect', 'disconnect', 'graph',
                     'status', 'serve', 'install', 'hooks', 'doorkeeper', 'ui', 'bridge', 'tray')
```

④ 分发：

```python link/cli.py 原文
    if args.cmd == 'ui':
        return _cmd_ui(args)
```

```python link/cli.py 改成
    if args.cmd == 'ui':
        return _cmd_ui(args)
    if args.cmd == 'tray':
        return _cmd_tray(args)
```

⑤ 命令函数（`_cmd_ui` 的后面）：

```python link/cli.py 原文
def _cmd_ui(args):
    """打开可视化界面（可以改部门名、启停 router）：前台服务到 Ctrl+C，退出码是 ui.run 的返回值。
    会话内走不到这里（前面已被操作者防线拒绝），link.ui 也就不会加载。"""
    from link import ui
    return ui.run(data_root=_data_root(), port=args.port)
```

```python link/cli.py 改成
def _cmd_ui(args):
    """打开可视化界面（可以改部门名、启停 router）：前台服务到 Ctrl+C，退出码是 ui.run 的返回值。
    会话内走不到这里（前面已被操作者防线拒绝），link.ui 也就不会加载。"""
    from link import ui
    return ui.run(data_root=_data_root(), port=args.port)


def _cmd_tray(args):
    """托盘常驻（托盘图标＋界面服务，见 link/tray.py）：跑到用户点"退出"，退出码是 tray.run 的返回值。
    会话内走不到这里（前面已被操作者防线拒绝），link.tray 也就不会加载。"""
    from link import tray
    return tray.run(data_root=_data_root(), port=args.port)
```

⑥ 仓库根目录新建 `start.cmd`（四行，纯 ASCII，行尾就按编辑器给的 LF）：

```bat start.cmd 新建
@echo off
rem Start the link_anything tray hidden (pythonw, no console window). Double-click this file.
cd /d "%~dp0"
start "" "C:\Users\kang\AppData\Local\Programs\Python\Python312\pythonw.exe" "%~dp0link\cli.py" tray
```

⑦ `link/remote.py` 两处。常量：

```python link/remote.py 原文
INSTALL_RECORD = 'install.json'
```

```python link/remote.py 改成
INSTALL_RECORD = 'install.json'
LAUNCHER = 'start.cmd'      # 双击启动托盘的批处理（项目根下）；install 把它带到安装目录根下
```

⑧ `install_local`（启动器排在最后：它拷不动不影响前三步）：

```python link/remote.py 原文
def install_local(config_path=None):
    """安装三步：拷代码到 install_root()、写 install.json（python＝本次安装的解释器，
    cli＝装好的 cli.py）、hooks_on 把本机钩子指到装好的那份。返回安装记录。"""
    root = install_root()
    install_code(root)
    rec = write_install_record(root, sys.executable, root / 'link' / 'cli.py')
    from link import cli   # cli 顶层 import 本模块，反向在这里才接上
    cli.hooks_on(config_path or cli.CONFIG_PATH)
    return rec
```

```python link/remote.py 改成
def install_launcher(dest, source=None):
    """把 source 根下的启动器 LAUNCHER（缺省是正在跑的这份代码的项目根）拷到 dest 根下，字节照搬，
    dest 不存在就建。源目录没有这个文件就不拷、返回 False（对面的部署包与测试夹具可能只有 link/）；
    拷不动抛 OSError，不吞。"""
    import shutil
    root = Path(source) if source is not None else Path(__file__).resolve().parent.parent
    src = root / LAUNCHER
    if not src.is_file():
        return False
    dst = Path(dest) / LAUNCHER
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    return True


def install_local(config_path=None):
    """安装：拷代码到 install_root()、写 install.json（python＝本次安装的解释器，
    cli＝装好的 cli.py）、hooks_on 把本机钩子指到装好的那份，最后把启动器 start.cmd 带到
    安装目录根下（源目录没有就不带）。启动器排在最后：它拷不动不影响前三步。返回安装记录。"""
    root = install_root()
    install_code(root)
    rec = write_install_record(root, sys.executable, root / 'link' / 'cli.py')
    from link import cli   # cli 顶层 import 本模块，反向在这里才接上
    cli.hooks_on(config_path or cli.CONFIG_PATH)
    install_launcher(root)
    return rec
```

- [ ] **Step 4: 跑测试，确认是绿的**

Run: `python -m unittest tests.test_cli -k tray -v`
Expected: 5 个用例 OK（`test_tray_script_invocation_by_absolute_path` 真起子进程，几秒）

Run: `python -m unittest tests.test_remote -k launcher -k start_cmd -k install_local -v`
Expected: `Ran 5 tests … OK`（4 条新的，加上既有的 `test_install_local_copies_code_writes_record_points_hooks_at_it`）

Run: `python -m unittest tests.test_cli tests.test_remote tests.test_tray`
Expected: `Ran 220 tests … OK`

- [ ] **Step 5: 提交**

```bash
git add link/cli.py link/remote.py start.cmd tests/test_cli.py tests/test_remote.py
git commit -m "feat(tray): 接线——link tray 子命令（操作者命令）、双击启动的 start.cmd、install 带上启动器"
```

**评审关注**：`tray` 在 `operator_cmds` 里（会话内退出 2）；`link.tray` 只在 `_cmd_tray` 里 import（钩子热路径不多背模块）；`install_launcher` 在 `hooks_on` 之后、拷不动原样抛出；`start.cmd` 纯 ASCII、四行。

---

### Task 6: 真实进程冒烟、文档对代码、全量回归

单元测试里的 pystray、弹窗、互斥体全是替身；这一步照双击 `start.cmd` 的真实形状（cmd → pythonw，没有控制台）起一遍真的，从进程表、端口、文件里取证。

**Files:**
- Create（不入库）: `%TEMP%\smoke_tray.py`
- Modify: `docs/superpowers/specs/2026-12-08-link-anything-tray-design.md`（§9 验收记录）

- [ ] **Step 1: 把冒烟脚本写到仓库外**——`%TEMP%\smoke_tray.py`

```python smoke_tray.py 新建
"""真实进程冒烟（不入库）：照双击 start.cmd 的真实形状起托盘——cmd → pythonw，没有控制台——验证
托盘进程在、界面服务在听且令牌防线照旧、router（pythonw 起的）写出心跳、日志有启动行且没有令牌、
同一个数据根第二次双击被拦住。用临时数据根，跑完清场。
用法：python smoke_tray.py <项目根>
"""
import http.client
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve()
CLI = str(ROOT / 'link' / 'cli.py')          # start.cmd 用绝对路径调它：进程表里按它认人
CREATE_NO_WINDOW = 0x08000000


def run_text(args):
    """跑一个只取输出的命令：输出按系统 OEM 代码页解码（netstat、tasklist、powershell 的中文提示是 GBK，
    不跟着 PYTHONIOENCODING 走），解不出的字符换成问号——这里只认 ASCII 的部分。"""
    return subprocess.run(args, capture_output=True, encoding='oem', errors='replace', timeout=60).stdout


def processes(needle, since):
    """命令行里带 needle、且在 since 之后创建的 pythonw 进程：{pid: 命令行}。以进程表为准。"""
    script = ("$ProgressPreference='SilentlyContinue'; Get-CimInstance Win32_Process "
              "-Filter \"Name='pythonw.exe'\" | ForEach-Object { '{0}|{1:o}|{2}' -f $_.ProcessId, "
              "$_.CreationDate, $_.CommandLine }")
    out = run_text(['powershell', '-NoProfile', '-Command', script])
    found = {}
    for line in out.splitlines():
        parts = line.split('|', 2)
        if len(parts) != 3 or needle.lower() not in parts[2].lower():
            continue
        created = time.mktime(time.strptime(parts[1][:19], '%Y-%m-%dT%H:%M:%S'))
        if created >= since - 2:
            found[int(parts[0])] = parts[2]
    return found


def listening_port(pid):
    """pid 在 127.0.0.1 上监听的端口（netstat 为准）；没有返回 None。"""
    out = run_text(['netstat', '-ano', '-p', 'TCP'])
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 5 and parts[1].startswith('127.0.0.1:') and parts[3] == 'LISTENING' \
                and parts[4] == str(pid):
            return int(parts[1].rsplit(':', 1)[1])
    return None


def get(port, path):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        conn.request('GET', path)
        res = conn.getresponse()
        return res.status, res.read()
    finally:
        conn.close()


def wait_for(probe, seconds, what):
    """每 0.5 秒问一次 probe，拿到真值就返回；到时限还没等到就报 what。"""
    deadline = time.time() + seconds
    while time.time() < deadline:
        value = probe()
        if value:
            return value
        time.sleep(0.5)
    raise AssertionError('等了 %s 秒：%s' % (seconds, what))


def kill(pid):
    subprocess.run(['taskkill', '/PID', str(pid), '/F'], capture_output=True, timeout=30)


def main():
    tmp = Path(tempfile.mkdtemp(prefix='link_tray_smoke_'))
    data = tmp / 'data'
    log = data / 'log' / 'tray.log'
    env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
    env['LINK_DATA'] = str(data)
    results = []
    began = time.time()

    def launch():
        t0 = time.time()
        subprocess.run(['cmd', '/c', str(ROOT / 'start.cmd')], cwd=str(ROOT), env=env,
                       creationflags=CREATE_NO_WINDOW, timeout=30, check=True)
        return t0

    def mine(verb):
        """这次冒烟拉起的进程（这份代码、began 之后创建的）：{pid: 命令行}。verb 是 '" tray' 或 ' serve'
        ——托盘的命令行照 start.cmd 原样带着引号（cli.py" tray），router 的命令行是 subprocess 拼的、
        路径里没有空格就不加引号（cli.py serve）。"""
        return processes(CLI + verb, began)

    def log_has(needle):
        return log.exists() and needle in log.read_text(encoding='utf-8')

    try:
        # 1. 照 start.cmd 起（cmd 自己不给窗口 → pythonw 没有控制台）：托盘进程出现
        launch()
        trays = wait_for(lambda: mine('" tray'), 30, '托盘进程没出现')
        assert len(trays) == 1, trays
        tray_pid = next(iter(trays))
        results.append('托盘进程：%d  %s' % (tray_pid, trays[tray_pid]))

        # 2. 界面服务在听：页面 200；没带令牌的 /api/state 403
        port = wait_for(lambda: listening_port(tray_pid), 20, '托盘进程没有监听端口')
        page, state = get(port, '/'), get(port, '/api/state')
        assert page[0] == 200 and b'<title>link</title>' in page[1], page
        assert state[0] == 403, state
        results.append('界面服务：127.0.0.1:%d，GET / → 200（%d 字节），GET /api/state 无令牌 → %d'
                       % (port, len(page[1]), state[0]))

        # 3. 启动时拉起了 router（托盘用 pythonw 起的），写出了心跳
        routers = wait_for(lambda: mine(' serve'), 20, 'router 进程没出现')
        assert len(routers) == 1, routers
        router_pid = next(iter(routers))
        wait_for(lambda: (data / 'router.heartbeat').exists(), 15, 'router 没写出心跳')
        results.append('router 进程：%d  %s' % (router_pid, routers[router_pid]))

        # 4. 日志：启动行（不带令牌）、启动 router 的结果；router 的 stderr 也接到了文件上
        wait_for(lambda: log_has('启动 router：'), 15, 'tray.log 里没有"启动 router："这一行')
        text = log.read_text(encoding='utf-8')
        start_line = [line for line in text.splitlines() if '已启动：界面服务' in line][0]
        assert ('已启动：界面服务 http://127.0.0.1:%d（令牌只在本进程内存里），数据根 %s' % (port, data)) in start_line, start_line
        assert '启动 router：started' in text, text
        assert '#token=' not in text, text
        assert (data / 'log' / 'router-stderr.log').is_file(), sorted(str(p) for p in data.rglob('*'))
        results.append('tray.log：' + ' ‖ '.join(line for line in text.splitlines()
                                                if '已启动' in line or '启动 router' in line))

        # 5. 同一个数据根再双击一次：第二个被拦住——它会弹窗等人点，这里不等：见到日志行就结束它
        launch()
        second = wait_for(lambda: {pid: cmd for pid, cmd in mine('" tray').items() if pid != tray_pid},
                          30, '第二个托盘进程没出现')
        assert len(second) == 1, second
        second_pid = next(iter(second))
        wait_for(lambda: log_has('link 托盘已经在运行'), 10, 'tray.log 里没有"已经在运行"这一行')
        kill(second_pid)
        refused = [line for line in log.read_text(encoding='utf-8').splitlines() if '已经在运行' in line][0]
        results.append('重复启动：第二个进程 %d 被拦住——%s' % (second_pid, refused))
        return results
    finally:
        # 清场：先请 router 退出（它自己的停止标记）；托盘不等、直接结束；再兜一遍这次冒烟拉起的进程；
        # 最后删临时目录
        if (data / 'router.heartbeat').exists():
            (data / 'router.stop').write_text('{}', encoding='utf-8')
        for pid in mine('" tray'):
            kill(pid)
        for _ in range(30):                            # router：等它自己退出，最多 15 秒
            if not mine(' serve'):
                break
            time.sleep(0.5)
        for pid in {**mine('" tray'), **mine(' serve')}:
            kill(pid)
        for _ in range(20):
            try:
                for path in sorted(tmp.rglob('*'), reverse=True):
                    path.unlink() if path.is_file() else path.rmdir()
                tmp.rmdir()
                break
            except OSError:
                time.sleep(0.5)


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')   # 结果里的中文照原样打出来
    for item in main():
        print(item)
    print('SMOKE OK')
```

- [ ] **Step 2: 跑冒烟**——在工作树的根目录下（屏幕上会闪过一个托盘图标；第 5 步会弹出一个"已经在运行"的对话框，脚本自己关掉它）

Run: `python "$TEMP/smoke_tray.py" .`
Expected: 五行取证、最后一行 `SMOKE OK`。对照（写计划时在仓库外副本上实跑的原样，端口、PID、路径会变）：

```
托盘进程：24872  "C:\Users\kang\AppData\Local\Programs\Python\Python312\pythonw.exe"  "C:\Users\kang\AppData\Local\Temp\link_tray_plan\dev\link\cli.py" tray
界面服务：127.0.0.1:59699，GET / → 200（4100 字节），GET /api/state 无令牌 → 403
router 进程：17728  C:\Users\kang\AppData\Local\Programs\Python\Python312\pythonw.exe C:\Users\kang\AppData\Local\Temp\link_tray_plan\dev\link\cli.py serve
tray.log：2026-12-08 23:24:21 已启动：界面服务 http://127.0.0.1:59699（令牌只在本进程内存里），数据根 C:\Users\kang\AppData\Local\Temp\link_tray_smoke_ik707gyi\data ‖ 2026-12-08 23:24:21 启动 router：started
重复启动：第二个进程 31544 被拦住——2026-12-08 23:24:22 link 托盘已经在运行（数据根 C:\Users\kang\AppData\Local\Temp\link_tray_smoke_ik707gyi\data）。
SMOKE OK
```

跑完确认没留东西（命令按 Git Bash 写；都不该有输出）：

```bash
ls -d "$TEMP"/link_tray_smoke_* 2>/dev/null
powershell -NoProfile -Command "(Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" | Where-Object { \$_.CommandLine -like '*<工作树路径>*' } | Measure-Object).Count"
```

Expected: 第一条找不到 `link_tray_smoke_*`；第二条打出 `0`。脚本半路抛异常时也走同一段清场；万一还有残留，按命令行里的工作树路径认、`taskkill /PID <pid> /F` 结束，再删临时目录。最后删掉 `$TEMP/smoke_tray.py`。

- [ ] **Step 3: 文档对代码**——逐条核对，改了代码的地方文档要跟上

1. `link/cli.py` 模块 docstring 的操作者清单里有 `tray`（Task 5 已改）。
2. `link/remote.py`：`install_local` 的 docstring 写了启动器排在最后（Task 5 已改）；`install` 子命令的 help 文案不变。
3. `link/tray.py` 的模块 docstring 与 spec §4.3 的九步对得上：重复启动时日志补写进文件、托盘出错强制退出、退出前等在途动作。
4. `sync.LINK_MODULES` 的注释"对面要跑 link 的全部模块"照旧成立——`tray` 不在里面（`test_the_remote_module_list_still_imports_without_pystray` 钉着）。
5. spec §9 换成验收记录（日期与全量的秒数照这次实跑填；其余数字是写计划时在仓库外副本上实跑的，跑出来不一样就先停下查原因）：

```markdown
## 9. 验收记录（<日期>，分支 tray）

- **基线**：`main@845f412` 全量 1058 全绿（仓库外副本，374.997 秒）。
- **新增用例**：43 条——`tests/test_tray.py` 33、`tests/test_cli.py` 5、`tests/test_remote.py` 4、`tests/test_ui.py` 1（它加在 `_ServerTest` 里，子类连测试方法一起继承、跑两遍，所以全量多 43）；全量 `Ran 1102 tests … OK`。
- **真实进程冒烟**：照 `start.cmd` 的真实形状（cmd → pythonw，没有控制台）起——托盘进程在、界面服务 `GET /` 200 且无令牌 `/api/state` 403、router 由 pythonw 起的托盘拉起并写出心跳、`tray.log` 有启动行与 `启动 router：started` 且没有令牌、同一数据根第二次启动被拦住并在日志里留了一行；清场后无残留进程、无残留目录。
- **写计划时抓到并修掉的真机问题**：①命名互斥体带路径会报 3 → 名字改成数据根的散列；②第二个托盘在开日志之前就被拦下，"已经在运行"那行在 pythonw 下无处可去 → 直接补写进 `tray.log`；③启动器用相对路径时进程表里认不出是哪份代码 → `cli.py` 改绝对路径。
- **留给用户的真机验收**（界面才能做的）：`python link\cli.py install` → 双击 `C:\Users\kang\.link_anything\start.cmd` → 托盘出现、不出终端窗口；点托盘三个页签里是真实的 agent 与工作流；右键四项各试一遍；退出后 `link status` 里 router 仍在线。
```

- [ ] **Step 4: 全量回归**

Run: `python -m unittest discover -s tests -t .`
Expected: `Ran 1102 tests … OK`（约 6 分 15 秒）

- [ ] **Step 5: 提交**

```bash
git add docs/superpowers/specs/2026-12-08-link-anything-tray-design.md
git commit -m "docs(tray): 验收记录——基线、新增用例、真实进程冒烟与三处真机修复"
```

**评审关注**：冒烟必须照 `start.cmd` 起、不许在会话里直接调 `tray.run()`；取证以进程表、端口、文件为准；跑完不许留进程与临时目录。

---

## 收尾

- 提交数以执行期裁定为准（写作时点是 7 个：开工的 docs 一次，Task 1–6 各一次）。
- 交给用户之前把 spec §9 的验收记录与计划里的数字对一遍。
- 用 superpowers:finishing-a-development-branch 决定怎么并回 `main`；并回去以后提醒用户：在自己的终端 `python link\cli.py install`，然后双击 `C:\Users\kang\.link_anything\start.cmd`。

## 执行记录（执行时填）

（执行期裁定、实际的红绿输出、偶发失败都记在这里。）

- 终审修复两笔（2026-12-09）：①`_serve` 中段包 try／`_log(traceback)`／raise——中段意外时"详情见 log\tray.log"成立（新用例 `test_a_failure_in_the_middle_of_serving_is_logged_in_full`）；②spec §4.4 的"四项一律后台"收窄为"启停两项"——打开界面留在消息线程，连点去重因此单线程（裁定见台账）。
- 终审 parked：install_launcher 按 install.json 现场重写 pythonw 路径（免绑本机）；install 顺序断言测试——未来改进，不阻塞。
