"""WorkBuddy 驱动类测试共用的无头 Chrome 夹具：起一个带调试端口的无头 Chrome、
打开模拟聊天页（tests/html/mock_chat.html），提供「把页面导航到指定查询参数」
的 _open；找不到 Chrome 的机器上整个用例类 skip。被 test_wbchat（通用冒烟）与
test_wb_acceptance（真机验收回归集）两个模块共用——两边的用例都靠同一套
「真 CDP 通道 + 模拟页」跑驱动。

Chrome 进程与临时 profile 由类级清理链收干净，unittest 不挂。本模块只依赖
标准库与 link.wbcdp（就绪探测要 find_page），不 import 其它被测代码。
"""
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

from link import wbcdp

MOCK_HTML = Path(__file__).resolve().with_name('html').joinpath('mock_chat.html')
BASE_URL = MOCK_HTML.as_uri()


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


@unittest.skipUnless(CHROME, '本机找不到 Chrome，跳过无头浏览器冒烟')
class MockPageChromeCase(unittest.TestCase):
    """类级起一个无头 Chrome（一个调试端口＋一个临时 profile），子类用 self.port
    连它；每条用例先 _open(query) 把（唯一的）模拟页标签导航到自己的模式。"""

    @classmethod
    def setUpClass(cls):
        cls.port = free_port()
        cls.user_data_dir = tempfile.mkdtemp(prefix='wbchat-chrome-')
        cls.chrome = subprocess.Popen([
            CHROME,
            '--headless=new',
            '--remote-debugging-port=%d' % cls.port,
            '--user-data-dir=%s' % cls.user_data_dir,
            '--remote-allow-origins=*',     # 新版 Chrome 的 DevTools ws 来源检查，宽开放行
            '--no-first-run',
            '--no-default-browser-check',
            BASE_URL,
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.addClassCleanup(cls._stop_chrome)
        # 就绪分两段：①调试端口 HTTP 应答 ②初始 mock_chat 标签注册进 /json/list
        # （两件事不同步：版本接口应答时页面目标可能还没建出来）
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                http_get('http://127.0.0.1:%d/json/version' % cls.port)
                break
            except OSError:
                time.sleep(0.2)
        else:
            cls._stop_chrome()                # 端口没起来：先自己收干净再跳过
            raise unittest.SkipTest('无头 Chrome 调试端口 10 秒内没起来')
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                wbcdp.find_page(cls.port, 'mock_chat', timeout=2.0)
                return
            except wbcdp.ConnectError:
                time.sleep(0.2)
        cls._stop_chrome()
        raise unittest.SkipTest('Chrome 起来了但 10 秒内没列出 mock_chat 页面')

    @classmethod
    def _stop_chrome(cls):
        """收干净 Chrome：terminate＋wait（僵死才 kill），再删临时 profile。幂等。"""
        if cls.chrome.poll() is None:
            cls.chrome.terminate()
        try:
            cls.chrome.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.chrome.kill()
            cls.chrome.wait(timeout=10)
        shutil.rmtree(cls.user_data_dir, ignore_errors=True)

    # ---- 夹具 ----

    def _open(self, query=''):
        """把（唯一的）模拟页标签导航到 BASE_URL+query 并等到加载完成。

        先跳 about:blank 再跳目标——同一 ws 连接上两跳：导航到相同 URL 时
        旧页面会提前满足「就绪」条件，隔一跳才无竞态；连接跨导航存活，中途
        evaluate 撞上下文切换窗口报 CDPError，捕获重试即可。
        """
        page = wbcdp.CDPPage(wbcdp.find_page(self.port, 'mock_chat', timeout=10.0),
                             timeout=10.0)
        try:
            self._goto(page, 'about:blank')
            self._goto(page, BASE_URL + query)
        finally:
            page.close()

    def _goto(self, page, url):
        page.send('Page.navigate', {'url': url})
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                if page.evaluate('document.readyState') == 'complete' \
                        and page.evaluate('document.location.href') == url:
                    return
            except wbcdp.CDPError:
                pass                          # 导航换执行上下文的窗口期：稍后重试
            time.sleep(0.1)
        raise AssertionError('页面没在 10 秒内就位：%s' % url)

    def _driver(self, **kwargs):
        """默认驱动的形状：连本类的调试端口、模拟页、稳定秒数缩到 0.3（快）。"""
        kwargs.setdefault('stable_seconds', 0.3)
        return wbcdp.WorkBuddyDriver(port=self.port, url_pattern='mock_chat', **kwargs)
