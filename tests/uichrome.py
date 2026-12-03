"""界面页面行为测试共用的无头 Chrome 夹具：类级起一个带调试端口的无头 Chrome（一个临时
profile），每条用例自己起一个界面服务（临时数据根＋随机端口），把 Chrome 里那个标签导航到
带令牌的地址，再经 CDP 在页面里执行 JS 读 DOM、点按钮。找不到 Chrome 的机器上整个用例类
skip。只依赖标准库与 link.wbcdp（find_page／CDPPage）；复用 tests.wbchrome 的找 Chrome、
拿空闲端口两样。不起 ui.run——它会打开操作者的默认浏览器。"""
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from link import ui, wbcdp
from link.store import Store
from tests.wbchrome import CHROME, free_port, http_get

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
        self.page = wbcdp.CDPPage(wbcdp.find_page(self.port, '', timeout=10.0), timeout=10.0)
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

    def wait(self, cond, timeout=10.0):
        """等页面里的 JS 表达式为真；导航换执行上下文的窗口期会抛 CDPError，稍后重试。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if self.page.evaluate(cond):
                    return
            except wbcdp.CDPError:
                pass
            time.sleep(0.1)
        raise AssertionError('页面没在 %s 秒内满足：%s' % (timeout, cond))
