"""页面行为测试（第五期）：起真的界面服务，在无头 Chrome 里点页签、读 DOM、往收件箱里放消息——
单文件页面里的逻辑没有别的办法验。一条用例验一处行为；断言只对着页面契约里的 id 与 class。"""
import json
import time

from link import bridge
from link.ported import now, read_json, write_json
from tests.uichrome import UiChromeCase
from tests.wbchrome import free_port


def msg(mid, sender, body, ts, **extra):
    m = {'id': mid, 'from': sender, 'body': body, 'ts': ts}
    m.update(extra)
    return m


class TestWorkflowView(UiChromeCase):
    """工作流页：左列表、中会话记录；link 的欢迎信与通知不显示。"""

    def setUp(self):
        self.start_ui()
        self.store.register('A', 'sid-A', 'local', '验收提问方', project='aspice')
        self.store.register('C', 'sid-C', 'local', '验收回答方')
        self.store.register('L', 'sid-L', 'local', '还没接线')
        self.store.add_edge('A', 'C')

    def open_workflow(self):
        self.open_ui()
        self.click('#tab-workflow')
        self.wait("document.querySelectorAll('#flows .row').length === 2")
        self.js("document.querySelector('#flows .row').click()")
        self.wait("!document.getElementById('pane-workflow').hidden")

    def test_rows_are_wired_groups_then_lone_agents(self):
        self.open_ui()
        self.assertEqual(self.js("document.getElementById('tab-workflow').textContent"), '工作流')
        self.assertEqual(self.js("document.getElementById('tab-bridge').textContent"), '桥接')
        self.click('#tab-workflow')
        self.wait("document.querySelectorAll('#flows .row').length === 2")
        self.assertEqual(self.js("document.getElementById('tab-workflow').getAttribute('aria-pressed')"), 'true')
        self.assertEqual(self.texts('#flows .row .row-name'), ['A、C', 'L'])          # 接着线的在前，没接线的跟在后面
        self.assertEqual(self.texts('#flows .row .row-line:last-child .row-sub'), ['还没有消息', '未接线'])
        self.assertIn('新建工作流', self.js("document.getElementById('new-flow').textContent"))
        self.js("document.querySelectorAll('#flows .row')[1].click()")                  # 一个人的工作流
        self.wait("!document.getElementById('pane-workflow').hidden")
        self.assertEqual(self.js("document.getElementById('flow-title').textContent"), 'L 未接线')
        self.assertEqual(self.texts('#flow-messages .msg'), [])                         # 没接线就没有会话记录

    def test_link_notices_are_hidden_and_the_rest_stays(self):
        self.store.deliver('C', msg('w1', 'link', '', 90.0, kind='welcome'))
        self.store.deliver('C', msg('m1', 'A', '现在几点？', 100.0))
        self.store.deliver('A', msg('b1', 'link', '退回：没接线', 101.0, kind='bounce'))
        self.store.deliver('C', msg('n1', 'link', '你的通道现在是：双向', 102.0, kind='notice'))   # 最新的一条，但不显示
        self.open_workflow()
        shown = self.texts('#flow-messages .msg')
        self.assertEqual(len(shown), 2)                      # 欢迎信、通道通知不显示；话和退回显示
        self.assertIn('现在几点？', shown[0])
        self.assertTrue(shown[1].startswith('系统消息（发给 A）：退回：没接线'))   # 消息没送到的线索，留着
        self.assertEqual(self.js("document.getElementById('flow-title').textContent"), 'A、C')
        # 列表的预览取最后一条会显示的消息——比退回还新的通道通知不算数
        self.assertEqual(self.js("document.querySelector('#flows .row .row-line:last-child .row-sub').textContent"), '退回：没接线')
        self.click('#tab-contacts')
        self.wait("document.getElementById('flows').hidden && document.getElementById('new-flow').hidden")   # 回通讯录：列表与按钮收起
