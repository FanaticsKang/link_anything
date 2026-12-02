"""WorkBuddyDriver 冒烟测试：起一个无头 Chrome 挂模拟聊天页（tests/html/
mock_chat.html），走真 CDP 通道跑通「打字→发送→等完成→读回复→关连接」全流程。
找不到 Chrome 或调试端口起不来时整类 skip（夹具在 tests/wbchrome.py，与真机
验收回归集 test_wb_acceptance 共用）。用例：①默认页（帧状态信号＋5 段流式）
markdown 往返；②?nobusy 页帧不带状态行，靠文本稳定兜底判完成且答案完整；
③?stall 页 busy 亮着的思考期文本长时间不动——稳定兜底不得抢答，答案照常完整；
④?forever 页流式不结束，硬超时到点带 [截断] 返回；⑤端口没人听＝ConnectError；
⑥new_chat 选择器找不到＝降级续在当前对话且经 log 回调记一行；⑦答案只含正文
——状态行与消耗页脚在 reply_body 节点之外，不得混进来；⑧续问（ask(new_topic=
False)）不点新建——消息区不清空、回答帧累积。模拟页自带两处真实页的坑：发送键
延迟启用（驱动必须等启用再点）与发送后的输入框残影（驱动必须先清空再打字）
——回归即红。真机验收实锤过的回归（续问抢答、虚拟化列表锚空、侧栏真结构回切）
在 test_wb_acceptance.py。"""
import unittest

from link import wbcdp

from tests.wbchrome import MockPageChromeCase, free_port


class TestWorkBuddyDriverSmoke(MockPageChromeCase):
    """每条用例先把（唯一的）模拟页标签导航到自己的模式再问。"""

    # ---- 用例 ----

    def test_ask_returns_markdown(self):
        self._open()
        out = self._driver().ask('你好')
        self.assertIn('收到：你好', out)
        self.assertIn('```', out)
        self.assertNotIn('[截断]', out)

    def test_missing_new_chat_button_logs_fallback(self):
        # spec §6.5：新建按钮找不到＝降级续在当前对话，要记日志（不是静默降级）
        self._open()
        lines = []
        driver = self._driver(selectors={'new_chat': '#no-such-button'}, log=lines.append)
        out = driver.ask('降级')
        self.assertIn('收到：降级', out)              # 降级不碍答题
        self.assertEqual(lines, ['新建对话按钮找不到，降级续在当前对话'])

    def test_completion_fallback_without_busy(self):
        self._open('?nobusy')                 # 全程无忙碌态：只能靠文本稳定兜底
        out = self._driver().ask('兜底')
        self.assertIn('收到：兜底', out)
        self.assertIn('流式第五段', out)       # 最后一段也在：稳定兜底等到了完整答案
        self.assertNotIn('[截断]', out)

    def test_busy_overrides_stable_text(self):
        # ?stall：第 2 段后停 0.8 秒（> stable_seconds）——busy 亮着、文本不动。
        # 钉「忙碌态优先」：思考期的静默不得让稳定兜底提前判完成，答案必须完整
        self._open('?stall')
        out = self._driver().ask('思考')
        self.assertIn('收到：思考', out)
        self.assertIn('流式第五段', out)      # 停顿之后的段也到了：没被兜底抢答
        self.assertNotIn('[截断]', out)

    def test_hard_timeout_truncates(self):
        self._open('?forever')                # 流式永不结束：只能靠硬超时
        driver = self._driver(total_timeout=1.0, stable_seconds=999)
        out = driver.ask('永动')
        self.assertTrue(out.endswith('\n\n[截断]'), out)

    def test_reply_excludes_status_and_footer(self):
        # W2 实锤：正文＝.cr-agent__content 的最后一个子节点；它前面的状态行
        # （已完成）与兄弟节点消耗页脚（共消耗…）都在正文之外，不得混进答案
        self._open()
        out = self._driver().ask('页脚')
        self.assertIn('收到：页脚', out)
        self.assertNotIn('已完成', out)
        self.assertNotIn('共消耗', out)
        self.assertNotIn('WorkBuddy', out)   # 帧头部的名字也不属于答案

    def test_clears_leftover_text_before_typing(self):
        # ?residue：输入框预置残留（发送键亮＝state 有字）——驱动必须先真键盘
        # 清空（Ctrl+A＋退格）再打字，否则残留会黏进新问题（W2 实锤的残影坑）
        self._open('?residue')
        out = self._driver().ask('新问题')
        self.assertIn('收到：新问题', out)
        self.assertNotIn('残留', out)          # 残留没被黏进问题

    def test_typing_lands_after_editor_remount(self):
        # ?remount：新建点击后 200ms 编辑器换装（旧元素连已打的字一起卸载）——
        # 钉「点完歇半秒＋打字落字验证重试」：换装窗口里丢的字必须被重打补回
        self._open('?remount')
        out = self._driver().ask('换装')
        self.assertIn('收到：换装', out)
        self.assertNotIn('[截断]', out)

    def test_empty_body_while_waiting_is_not_complete(self):
        # ?nobusy&delayfirst：帧已挂、正文空着 0.8 秒（> stable_seconds）、无状态
        # 属性——空正文不得被稳定兜底当「答完」（W2 第四轮实锤：思考期交白卷）
        self._open('?nobusy&delayfirst')
        out = self._driver().ask('首字')
        self.assertIn('收到：首字', out)
        self.assertNotIn('[截断]', out)

    def test_unreachable_port_raises_connect_error(self):
        driver = wbcdp.WorkBuddyDriver(port=free_port(), url_pattern='mock_chat')
        with self.assertRaises(wbcdp.ConnectError):
            driver.ask('x')

    # ---- 对话同步的第一层在模拟页上的冒烟 ----

    def test_continue_without_new_topic_keeps_frames(self):
        # 续问（new_topic=False）＝不点新建：消息区不被清空，回答帧累积——
        # 点了新建的话 mock 会清掉全部消息，帧数会回到 1
        self._open()
        driver = self._driver()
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


if __name__ == '__main__':
    unittest.main()
