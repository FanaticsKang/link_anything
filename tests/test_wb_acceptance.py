"""WorkBuddy 桥真机验收回归集——2026-12-02 W2'–W4' 验收暴露的三个问题，逐个钉住。

每个问题都是真机上实际撞到的，对应一笔修复提交；这里用模拟页（tests/html/
mock_chat.html）复刻触发条件，让修复前必红、修复后恒绿。通用冒烟在
test_wbchat.py，本模块只收「真机实锤过」的回归。

┌──┬──────────────────────────────┬──────────────────────────────────┬──────────┐
│# │ 真机现象                       │ 根因                              │ 修复提交  │
├──┼──────────────────────────────┼──────────────────────────────────┼──────────┤
│1 │ 同话题第二问 7 秒就回信，拿    │ 续问发送后新帧壳先挂、内容块/状态  │ c4c9751  │
│  │ 到的是第一问的答案（WorkBuddy  │ 行晚挂；「全文档最后一条正文」在该  │          │
│  │ 还在生成第二问）                │ 窗口里＝上一轮旧答案（非空＋稳定＋  │          │
│  │                                │ 不忙），稳定兜底抢答               │          │
│2 │ 第三问等了 180 秒只回「[截断]」 │ 消息列表虚拟化（cr-message-list--   │ 317b914  │
│  │ （WorkBuddy 22 秒就答完了）    │ virtual-anchored），旧帧卸载让       │          │
│  │                                │ .cr-frame--left 数量/序号漂移，按序  │          │
│  │                                │ 号锚新帧锚空→硬超时读空            │          │
│3 │ 侧栏回切靠猜的选择器（空串），   │ 未勘察；真机条目全文混相对时间戳、  │ b9c2fc1  │
│  │ 真机上恒走降级                  │ 标题在 CSS-module 散列节点里        │          │
└──┴──────────────────────────────┴──────────────────────────────────┴──────────┘

修法（#1/#2 共用）：答案帧改**身份锚**——最后一条文本含本问开头的
.cr-frame--right（用户的问题帧）之后的第一条 .cr-frame--left；完成判定与读回
都锚这一帧。#3：SELECTORS 回填真机值（.conversation-item / [class*="_titleStatic"] /
[class*="_selected_"]），匹配改标题节点全等。

用例：
  #1 test_continuation_does_not_answer_with_previous_reply（?latebody）
  #2 test_new_answer_stays_addressable_in_virtualized_list（?virtual 三问）
  #1+#2 test_virtualized_list_with_late_body（两条件叠加，三问）
  #3 test_sidebar_switch_matches_title_node_not_item_text（真结构回切回路）
      TestSidebarSelectorGuard（回填值钉死＋空串守卫不开连接）
  锚的纯函数 TestQuestionHead（_q_head 折叠空白、截 30 字）"""
import unittest

from link import wbcdp

from tests.wbchrome import MockPageChromeCase


class TestAcceptanceRegressions(MockPageChromeCase):

    def test_continuation_does_not_answer_with_previous_reply(self):
        # #1：?latebody＝帧壳先挂、内容块迟到 0.8 秒（> stable_seconds）。续问时
        # 全文档最后一条 reply_body 还是上一轮的旧正文——修复前第二问拿到的就是
        # 第一问的答案（真机：7 秒回信、1054 字与首答逐字相同）
        self._open('?latebody')
        driver = self._driver()
        out1 = driver.ask('第一问')
        out2 = driver.ask('第二问', new_topic=False)
        self.assertIn('收到：第一问', out1)
        self.assertIn('收到：第二问', out2)
        self.assertNotIn('收到：第一问', out2)

    def test_new_answer_stays_addressable_in_virtualized_list(self):
        # #2：?virtual＝每条答完只保留最后 3 帧（真实页 cr-message-list--
        # virtual-anchored 的实况）。三问后 .cr-frame--left 问前数 2、答后还是 2
        # （最旧那条已卸载）——按序号锚 frames[baseline] 锚空，修复前第三问
        # 等满硬超时只回 '[截断]'（真机 180 秒）
        self._open('?virtual')
        driver = self._driver(total_timeout=3.0)     # 缩短硬超时：锚空时快红
        out1 = driver.ask('第一问')
        out2 = driver.ask('第二问', new_topic=False)
        out3 = driver.ask('第三问', new_topic=False)
        self.assertIn('收到：第一问', out1)
        self.assertIn('收到：第二问', out2)
        self.assertIn('收到：第三问', out3)
        self.assertNotIn('[截断]', out3)

    def test_virtualized_list_with_late_body(self):
        # #1+#2 叠加＝真机最坏情形：旧帧卸载的同时新帧内容迟到。锚必须既不靠
        # 序号、也不靠「最后一条正文」，而是「本问问题帧之后的第一条左帧」——
        # 两条件一起上，三问各归各、无截断
        self._open('?virtual&latebody')
        driver = self._driver(total_timeout=3.0)
        outs = [driver.ask('第一问')]
        outs.append(driver.ask('第二问', new_topic=False))
        outs.append(driver.ask('第三问', new_topic=False))
        self.assertIn('收到：第一问', outs[0])
        self.assertIn('收到：第二问', outs[1])
        self.assertIn('收到：第三问', outs[2])
        for i, out in enumerate(outs):
            self.assertNotIn('[截断]', out, '第 %d 问被截断' % (i + 1))
            for j in range(1, 4):
                if j != i + 1:
                    self.assertNotIn('收到：第%s问' % '一二三'[j - 1], out,
                                     '第 %d 问拿到了第 %d 问的答案' % (i + 1, j))

    def test_sidebar_switch_matches_title_node_not_item_text(self):
        # #3：mock 侧栏照真机结构（卡片内 _titleStatic 节点＝纯标题、旁边
        # _time 节点＝时间戳、当前项卡片挂 _selected_ 类）。读标题必须只取标题
        # 节点（等值断言：带上了时间戳就不等）；回切按标题节点全等匹配（条目
        # 全文含时间戳永远对不上——修复前选择器空串，回切恒 False）
        self._open()
        driver = self._driver()
        self.assertEqual(driver.current_topic_title(), '')        # 还没建话题
        driver.ask('第一个问题')
        self.assertEqual(driver.current_topic_title(), '第一个问题')  # 不带「刚刚」
        driver.ask('第二个问题')                                    # 新话题＝新条目
        self.assertEqual(driver.current_topic_title(), '第二个问题')
        self.assertTrue(driver.switch_topic('第一个问题'))          # 点旧条目切回
        self.assertEqual(driver.current_topic_title(), '第一个问题')
        self.assertFalse(driver.switch_topic('没有这个话题'))       # 不在：False 不抛
        self.assertIn('收到：续问', driver.ask('续问', new_topic=False))


class TestSidebarSelectorGuard(unittest.TestCase):
    """#3 的守卫面：W1' 回填值钉死（改这里＝选择器被覆盖，先醒一下）；选择器
    被清空/显式置空时两个侧栏读法在开连接之前就返回「读不到」——回切走降级、
    标题走兜底。"""

    def test_sidebar_selectors_are_backfilled(self):
        self.assertEqual(wbcdp.SELECTORS['sidebar_item'], '.conversation-item')
        self.assertEqual(wbcdp.SELECTORS['sidebar_title'], '[class*="_titleStatic"]')
        self.assertEqual(wbcdp.SELECTORS['sidebar_active'], '[class*="_selected_"]')

    def test_empty_selector_short_circuits_without_connecting(self):
        # port=1 没人听：短路发生在 find_page 之前，去连了就会 ConnectError 红
        driver = wbcdp.WorkBuddyDriver(port=1, url_pattern='mock_chat',
                                       selectors={'sidebar_item': ''})
        self.assertEqual(driver.current_topic_title(), '')
        self.assertFalse(driver.switch_topic('任意话题'))
        driver = wbcdp.WorkBuddyDriver(port=1, url_pattern='mock_chat',
                                       selectors={'sidebar_title': ''})
        self.assertEqual(driver.current_topic_title(), '')
        self.assertFalse(driver.switch_topic('任意话题'))


class TestQuestionHead(unittest.TestCase):
    """锚的纯函数：问题开头＝空白折叠成单空格、取前 30 字——与 JS 侧右帧
    innerText 的折叠规则一致，锚才对得上。"""

    def test_folds_whitespace_and_truncates_to_30(self):
        self.assertEqual(wbcdp._q_head('  用 Go\n\t写一个  快速排序  '),
                         '用 Go 写一个 快速排序')
        self.assertEqual(len(wbcdp._q_head('长' * 100)), 30)

    def test_exactly_30_chars_kept_intact(self):
        self.assertEqual(wbcdp._q_head('一' * 30), '一' * 30)

    def test_non_string_is_stringified(self):
        self.assertEqual(wbcdp._q_head(12345), '12345')


if __name__ == '__main__':
    unittest.main()
