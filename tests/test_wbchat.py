"""WorkBuddyDriver 冒烟测试：起一个无头 Chrome 挂模拟聊天页（tests/html/
mock_chat.html），走真 CDP 通道跑通「打字→发送→等完成→读回复→关连接」全流程。
找不到 Chrome 或调试端口起不来时整类 skip。用例：①默认页（帧状态信号＋
5 段流式）markdown 往返；②?nobusy 页帧不带 data-status，靠文本稳定兜底判完成
且答案完整；③?stall 页 busy 亮着的思考期文本长时间不动——稳定兜底不得抢答，
答案照常完整；④?forever 页流式不结束，硬超时到点带 [截断] 返回；⑤端口没人
听＝ConnectError；⑥new_chat 选择器找不到＝降级续在当前对话且经 log 回调记
一行；⑦答案只含正文——状态行与消耗页脚在 reply_body 节点之外，不得混进来；
⑧续问（ask(new_topic=False)）不点新建——消息区不清空、回答帧累积；⑨侧栏
回切——建两个话题后 current_topic_title 读得到当前标题、switch_topic 点旧
条目切回、条目不在返回 False（mock 页带 ul.workspace-task-list 侧栏：新建＝
加一条占位条目、首轮答完起标题、点条目＝清空消息区模拟换话题）。另有一个
不依赖 Chrome 的类钉 sidebar_item 未勘察（值空串）时两个侧栏读法不开连接就
报「读不到」。模拟页自带两处真实页的坑：发送键延迟启用（驱动必须等启用再
点）与发送后的输入框残影（驱动必须先清空再打字）——回归即红。Chrome 进程
与临时 profile 由类级清理链收干净，unittest 不挂。"""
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
        r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
        os.path.join(os.environ.get('LOCALAPPDATA', ''),
                     r'Google\Chrome\Application\chrome.exe'),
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
class TestWorkBuddyDriverSmoke(unittest.TestCase):
    """每条用例先把（唯一的）模拟页标签导航到自己的模式再问。"""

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

    # ---- 用例 ----

    def test_ask_returns_markdown(self):
        self._open()
        driver = wbcdp.WorkBuddyDriver(port=self.port, url_pattern='mock_chat',
                                       stable_seconds=0.3)
        out = driver.ask('你好')
        self.assertIn('收到：你好', out)
        self.assertIn('```', out)
        self.assertNotIn('[截断]', out)

    def test_missing_new_chat_button_logs_fallback(self):
        # spec §6.5：新建按钮找不到＝降级续在当前对话，要记日志（不是静默降级）
        self._open()
        lines = []
        driver = wbcdp.WorkBuddyDriver(port=self.port, url_pattern='mock_chat',
                                       stable_seconds=0.3,
                                       selectors={'new_chat': '#no-such-button'},
                                       log=lines.append)
        out = driver.ask('降级')
        self.assertIn('收到：降级', out)              # 降级不碍答题
        self.assertEqual(lines, ['新建对话按钮找不到，降级续在当前对话'])

    def test_completion_fallback_without_busy(self):
        self._open('?nobusy')                 # 全程无忙碌态：只能靠文本稳定兜底
        driver = wbcdp.WorkBuddyDriver(port=self.port, url_pattern='mock_chat',
                                       stable_seconds=0.3)
        out = driver.ask('兜底')
        self.assertIn('收到：兜底', out)
        self.assertIn('流式第五段', out)       # 最后一段也在：稳定兜底等到了完整答案
        self.assertNotIn('[截断]', out)

    def test_busy_overrides_stable_text(self):
        # ?stall：第 2 段后停 0.8 秒（> stable_seconds）——busy 亮着、文本不动。
        # 钉「忙碌态优先」：思考期的静默不得让稳定兜底提前判完成，答案必须完整
        self._open('?stall')
        driver = wbcdp.WorkBuddyDriver(port=self.port, url_pattern='mock_chat',
                                       stable_seconds=0.3)
        out = driver.ask('思考')
        self.assertIn('收到：思考', out)
        self.assertIn('流式第五段', out)      # 停顿之后的段也到了：没被兜底抢答
        self.assertNotIn('[截断]', out)

    def test_hard_timeout_truncates(self):
        self._open('?forever')                # 流式永不结束：只能靠硬超时
        driver = wbcdp.WorkBuddyDriver(port=self.port, url_pattern='mock_chat',
                                       total_timeout=1.0, stable_seconds=999)
        out = driver.ask('永动')
        self.assertTrue(out.endswith('\n\n[截断]'), out)

    def test_reply_excludes_status_and_footer(self):
        # W2 实锤：正文＝.cr-agent__content 的最后一个子节点；它前面的状态行
        # （已完成）与兄弟节点消耗页脚（共消耗…）都在正文之外，不得混进答案
        self._open()
        driver = wbcdp.WorkBuddyDriver(port=self.port, url_pattern='mock_chat',
                                       stable_seconds=0.3)
        out = driver.ask('页脚')
        self.assertIn('收到：页脚', out)
        self.assertNotIn('已完成', out)
        self.assertNotIn('共消耗', out)
        self.assertNotIn('WorkBuddy', out)   # 帧头部的名字也不属于答案

    def test_clears_leftover_text_before_typing(self):
        # ?residue：输入框预置残留（发送键亮＝state 有字）——驱动必须先真键盘
        # 清空（Ctrl+A＋退格）再打字，否则残留会黏进新问题（W2 实锤的残影坑）
        self._open('?residue')
        driver = wbcdp.WorkBuddyDriver(port=self.port, url_pattern='mock_chat',
                                       stable_seconds=0.3)
        out = driver.ask('新问题')
        self.assertIn('收到：新问题', out)
        self.assertNotIn('残留', out)          # 残留没被黏进问题

    def test_typing_lands_after_editor_remount(self):
        # ?remount：新建点击后 200ms 编辑器换装（旧元素连已打的字一起卸载）——
        # 钉「点完歇半秒＋打字落字验证重试」：换装窗口里丢的字必须被重打补回
        self._open('?remount')
        driver = wbcdp.WorkBuddyDriver(port=self.port, url_pattern='mock_chat',
                                       stable_seconds=0.3)
        out = driver.ask('换装')
        self.assertIn('收到：换装', out)
        self.assertNotIn('[截断]', out)

    def test_empty_body_while_waiting_is_not_complete(self):
        # ?nobusy&delayfirst：帧已挂、正文空着 0.8 秒（> stable_seconds）、无状态
        # 属性——空正文不得被稳定兜底当「答完」（W2 第四轮实锤：思考期交白卷）
        self._open('?nobusy&delayfirst')
        driver = wbcdp.WorkBuddyDriver(port=self.port, url_pattern='mock_chat',
                                       stable_seconds=0.3)
        out = driver.ask('首字')
        self.assertIn('收到：首字', out)
        self.assertNotIn('[截断]', out)

    def test_unreachable_port_raises_connect_error(self):
        driver = wbcdp.WorkBuddyDriver(port=free_port(), url_pattern='mock_chat')
        with self.assertRaises(wbcdp.ConnectError):
            driver.ask('x')

    # ---- 对话同步三层在模拟页上的冒烟（侧栏条目由 mock 脚本增删） ----

    def test_continue_without_new_topic_keeps_frames(self):
        # 续问（new_topic=False）＝不点新建：消息区不被清空，回答帧累积——
        # 点了新建的话 mock 会清掉全部消息，帧数会回到 1
        self._open()
        driver = wbcdp.WorkBuddyDriver(port=self.port, url_pattern='mock_chat',
                                       stable_seconds=0.3)
        out1 = driver.ask('你好')
        out2 = driver.ask('再问', new_topic=False)
        self.assertIn('收到：你好', out1)
        self.assertIn('收到：再问', out2)
        page = wbcdp.CDPPage(wbcdp.find_page(self.port, 'mock_chat', timeout=10.0),
                             timeout=10.0)
        try:
            frames = page.evaluate('document.querySelectorAll(".cr-frame--left").length')
        finally:
            page.close()
        self.assertEqual(frames, 2)    # 第一轮的帧还在＝第二轮没点新建

    def test_continue_late_body_waits_for_new_frame(self):
        # ?latebody＝帧壳先挂、内容块迟到 0.8 秒（W 真机实锤的竞态窗口）：
        # 续问时新帧计数已增、新帧的 reply_body 还不存在——完成判定若读
        # 「文档里最后一条正文」（＝上一轮旧答案，非空＋稳定＋不忙），稳定
        # 兜底会在窗口里抢答旧正文（真机上 7 秒就把第一问的答案交了差）。
        # 回归钉：两问的答案必须各归各，第二问拿到的不得是第一问的正文。
        self._open('?latebody')
        driver = wbcdp.WorkBuddyDriver(port=self.port, url_pattern='mock_chat',
                                       stable_seconds=0.3)
        out1 = driver.ask('第一问')
        out2 = driver.ask('第二问', new_topic=False)
        self.assertIn('收到：第一问', out1)
        self.assertIn('收到：第二问', out2)
        self.assertNotIn('收到：第一问', out2)

    def test_virtualized_list_keeps_new_answer_addressable(self):
        # ?virtual＝虚拟化列表（W 真机实锤：cr-message-list--virtual-anchored，
        # 每条答完只保留最后 3 帧、最旧的卸载）：三问后 .cr-frame--left 的数量
        # 与序号都漂了（问前数 2、答后还是 2，最旧那条已卸载）——按序号/计数
        # 锚定新帧会锚空（硬超时＋读空＝'[截断]'，真机上第三问就是这样交的
        # 白卷）。回归钉：第三问必须拿到第三问的答案，且不带 [截断]。
        self._open('?virtual')
        driver = wbcdp.WorkBuddyDriver(port=self.port, url_pattern='mock_chat',
                                       stable_seconds=0.3, total_timeout=3.0)
        out1 = driver.ask('第一问')
        out2 = driver.ask('第二问', new_topic=False)
        out3 = driver.ask('第三问', new_topic=False)
        self.assertIn('收到：第一问', out1)
        self.assertIn('收到：第二问', out2)
        self.assertIn('收到：第三问', out3)
        self.assertNotIn('[截断]', out3)

    def test_new_topic_and_switch_topic_roundtrip(self):
        # 侧栏回切全回路（W1' 勘察回填后走真实选择器默认值，mock 结构照真实
        # 侧栏）：建两个话题（各一轮，mock 在答完时起标题）→ 读当前标题 →
        # 点旧条目切回（mock 清空消息区模拟换话题）→ 条目不在＝False
        self._open()
        driver = wbcdp.WorkBuddyDriver(port=self.port, url_pattern='mock_chat',
                                       stable_seconds=0.3)
        self.assertEqual(driver.current_topic_title(), '')       # 还没建话题：读不到
        driver.ask('第一个问题')
        self.assertEqual(driver.current_topic_title(), '第一个问题')  # 答完起了标题
        driver.ask('第二个问题')                                   # 新话题＝新建条目
        self.assertEqual(driver.current_topic_title(), '第二个问题')
        self.assertTrue(driver.switch_topic('第一个问题'))         # 点旧条目切回
        self.assertEqual(driver.current_topic_title(), '第一个问题')
        self.assertFalse(driver.switch_topic('没有这个话题'))      # 条目不在：False 不抛
        out = driver.ask('续问', new_topic=False)                  # 切回后续问
        self.assertIn('收到：续问', out)


class TestSidebarDefaults(unittest.TestCase):
    """侧栏选择器守卫（W1' 已勘察回填——默认值非空；空串留给「选择器失效被
    清空/显式覆盖」的情形）：两个侧栏读法在开连接之前就返回「读不到」——
    回切走降级、标题走兜底。"""

    def test_sidebar_selectors_are_backfilled(self):
        # W1' 真机勘察定谳值——改这里＝选择器回填被覆盖，先醒一下
        self.assertEqual(wbcdp.SELECTORS['sidebar_item'], '.conversation-item')
        self.assertEqual(wbcdp.SELECTORS['sidebar_title'], '[class*="_titleStatic"]')
        self.assertEqual(wbcdp.SELECTORS['sidebar_active'], '[class*="_selected_"]')

    def test_empty_selector_short_circuits_without_connecting(self):
        # port=1 没人听：短路发生在 find_page 之前，去连了就会 ConnectError 红
        driver = wbcdp.WorkBuddyDriver(port=1, url_pattern='mock_chat',
                                       selectors={'sidebar_item': ''})
        self.assertEqual(driver.current_topic_title(), '')
        self.assertFalse(driver.switch_topic('任意话题'))


if __name__ == '__main__':
    unittest.main()
