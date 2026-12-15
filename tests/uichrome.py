"""界面页面行为测试共用的无头 Chrome 夹具：类级起一个带调试端口的无头 Chrome（一个临时
profile），每条用例自己起一个界面服务（临时数据根＋随机端口），把 Chrome 里那个标签导航到
带令牌的地址，再经 CDP 在页面里执行 JS 读 DOM、点按钮。找不到 Chrome 的机器上整个用例类
skip。只依赖标准库与 tests.cdp（find_page／CDPPage）；找 Chrome、拿空闲端口、直连 GET
三样帮手在本文件自带（原 tests/wbchrome.py 的，2026-12-09 桥移除时搬入）。不起 ui.run——
它会打开操作者的默认浏览器。"""
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from link import ui
from link.store import Store
from tests import cdp


def find_chrome():
    """找本机 Chrome：PATH 里的 chrome 优先，再扫常见安装路径；找不到返回 None。"""
    path = shutil.which('chrome')
    if path:
        return path
    candidates = [
        r'C:\Program Files\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files (x86)\Google\Chrome\application\chrome.exe',
        os.path.join(os.environ.get('LOCALAPPDATA', ''),
                     r'Google\Chrome\application\chrome.exe'),
    ]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


CHROME = find_chrome()


def free_port():
    """拿一个此刻没人监听的回环端口（bind 拿号后立刻关掉）。"""
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


def http_get(url, timeout=2.0):
    """直连 GET（空代理 opener，绕开常驻系统代理）；失败抛 OSError。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as resp:
        return resp.read()


def seed_os_password_cache(user_data_dir):
    """新 profile 落地前播种 Local State 的 OS 密码缓存，让 Chrome 免做"Windows 密码是否
    为空"探测。Chrome 158 对全新 profile 首启会经 device_reauth 自检调
    password_manager_util_win.cc 的 CheckBlankPasswordWithPrefs：用空密码 LogonUserW 探测，
    本机账户有密码→必失败→4625 计入锁定策略（2026-12-09 根因，探针实锤）。这里写入 Chrome
    自己查完会存的两个值让 need_recheck 判假，永不探测。形状照抄 Chrome 158 的落盘格式：
    Local State 里嵌套在 "password_manager" 字典下，时间戳是十进制字符串（int64 pref 存成
    string，JSON 数字会被当 double 读不回来，实测踩过）。Local State 已存在时不覆盖。"""
    path = Path(user_data_dir) / 'Local State'
    if path.exists():
        return
    # base::Time 内部值＝1601-01-01 起的微秒；种子永远新于"密码上次修改时间"，复查恒不触发
    future = int((time.time() + 30 * 86400) * 1_000_000) + 11644473600000000
    path.write_text(json.dumps({
        'password_manager': {
            'os_password_blank': False,
            'os_password_last_changed': str(future),
        },
    }), encoding='utf-8')

TOKEN = 'tok-page'
# 页面拆分（2026-12-03）后脚本走 /static/ 外部文件异步加载：导航返回时脚本可能还没执行，原来的
# "!#list.hidden" 会在脚本执行前瞬间为真（标记本来不带 hidden，首渲染才藏）。真等两件事：脚本执行完
# （poll 已定义）、第一份快照到手（state 非空——取到后左栏才显示）
READY = "typeof poll === 'function' && state !== null"


@unittest.skipUnless(CHROME, '本机找不到 Chrome，跳过页面行为测试')
class UiChromeCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.port = free_port()
        cls.user_data_dir = tempfile.mkdtemp(prefix='link-ui-chrome-')
        seed_os_password_cache(cls.user_data_dir)
        cls.chrome = subprocess.Popen([
            CHROME, '--headless=new',
            '--remote-debugging-port=%d' % cls.port,
            '--user-data-dir=%s' % cls.user_data_dir,
            '--remote-allow-origins=*',
            '--no-first-run', '--no-default-browser-check',
            'about:blank',
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.addClassCleanup(cls._stop_chrome)
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                http_get('http://127.0.0.1:%d/json/version' % cls.port)
                return
            except OSError:
                time.sleep(0.2)
        raise unittest.SkipTest('无头 Chrome 调试端口 10 秒内没起来')

    @classmethod
    def _stop_chrome(cls):
        if cls.chrome.poll() is None:
            cls.chrome.terminate()
        try:
            cls.chrome.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.chrome.kill()
            cls.chrome.wait(timeout=10)
        shutil.rmtree(cls.user_data_dir, ignore_errors=True)

    def start_ui(self):
        """起界面服务：临时数据根、随机端口。self.store 是它的 Store，测试往里造数据。"""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        self.server = ui.make_server(self._tmp.name, token=TOKEN, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def open_ui(self):
        """把 Chrome 的标签导航到界面地址，等第一份快照上屏。之后用 self.js 取 DOM、self.click 点。"""
        self.page = cdp.CDPPage(cdp.find_page(self.port, '', timeout=10.0), timeout=10.0)
        self.addCleanup(self.page.close)
        self.page.send('Page.navigate', {'url': self.server.url})
        self.wait(READY)

    def js(self, expr):
        return self.page.evaluate(expr)

    def texts(self, selector):
        """页面里一组元素的文字。"""
        return self.js('[...document.querySelectorAll(%s)].map((n) => n.textContent)' % json.dumps(selector))

    def click(self, selector):
        """点页面里的一个元素（按 id 或选择器）。"""
        self.page.evaluate('document.querySelector(%s).click()' % json.dumps(selector))

    def click_modal_button(self, label):
        """点弹层里文字是 label 的按钮。"""
        self.js("[...document.querySelectorAll('#modal button')]"
                ".find((b) => b.textContent === %s).click()" % json.dumps(label))

    def wait(self, cond, timeout=10.0):
        """等页面里的 JS 表达式为真；导航换执行上下文的窗口期会抛 CDPError，稍后重试。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if self.page.evaluate(cond):
                    return
            except cdp.CDPError:
                pass
            time.sleep(0.1)
        raise AssertionError('页面没在 %s 秒内满足：%s' % (timeout, cond))
