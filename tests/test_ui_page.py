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
        # “话题”小标题是桥接页专属的：回到通讯录要跟着收起
        self.assertTrue(self.js("document.getElementById('topics-title').hidden"))


class TestDiagram(UiChromeCase):
    """排布图：框与箭头，新消息点亮它经过的箭头，3 秒后暗成留痕。"""

    def setUp(self):
        self.start_ui()
        self.store.register('A', 'sid-A', 'local', '', project='aspice')
        self.store.register('C', 'sid-C', 'local', '')
        self.store.add_edge('A', 'C')
        self.open_ui()
        self.click('#tab-workflow')
        self.js("document.querySelector('#flows .row').click()")
        self.wait("document.querySelectorAll('#flow-canvas .dg-arrow').length === 2")

    def arrow(self, a, b):
        return self.js('document.querySelector(\'#flow-canvas .dg-arrow[data-from="%s"][data-to="%s"]\').getAttribute(\'class\')'
                       % (a, b))

    def end(self, a, b, key):
        """一根箭头记在自己身上的端点坐标（dataset 里的 x1／y1／x2／y2）。"""
        return self.js('document.querySelector(\'#flow-canvas .dg-arrow[data-from="%s"][data-to="%s"]\').dataset.%s'
                       % (a, b, key))

    def box_corner(self, name):
        """一个框左上角的坐标（取整）：摆法对着它验。"""
        return (self.js('Math.round(+document.querySelector(\'#flow-canvas .dg-box[data-name="%s"] rect\').getAttribute(\'x\'))' % name),
                self.js('Math.round(+document.querySelector(\'#flow-canvas .dg-box[data-name="%s"] rect\').getAttribute(\'y\'))' % name))

    def test_boxes_carry_name_and_project_and_each_direction_is_an_arrow(self):
        self.assertEqual(self.texts('#flow-canvas .dg-box .dg-name'), ['A', 'C'])
        self.assertEqual(self.js("document.querySelector('#flow-canvas .dg-box[data-name=\"A\"] .dg-sub').textContent"), 'aspice')
        self.assertEqual(self.js("document.querySelector('#flow-canvas .dg-box[data-name=\"C\"] .dg-sub')"), None)   # 没有项目就不写
        self.assertEqual(self.js("document.querySelector('#flow-canvas .dg-box[data-name=\"A\"] title').textContent"), 'A')
        self.assertEqual((self.arrow('A', 'C'), self.arrow('C', 'A')), ('dg-arrow', 'dg-arrow'))   # 还没有消息：都没用过

    def test_two_members_stand_left_and_right_with_two_parallel_arrows(self):
        # 两个框左右各一（名字小的在左，框心相距 200）；两个方向并行的两根让开 9 像素，名字小的那根在上；
        # 箭头从框边出发、到对面框边前停（给箭头尖留地方）
        self.assertEqual((self.box_corner('A'), self.box_corner('C')), ((45, 103), (245, 103)))
        self.assertEqual((self.end('A', 'C', 'y1'), self.end('C', 'A', 'y1')), ('125.5', '134.5'))
        self.assertEqual((self.end('A', 'C', 'sx'), self.end('A', 'C', 'sy'), self.end('C', 'A', 'sy')), ('0', '-4.5', '4.5'))
        self.assertEqual((self.end('A', 'C', 'x1'), self.end('A', 'C', 'x2')), ('161', '231'))

    def test_a_lone_agent_is_one_box_in_the_middle(self):
        self.store.register('L', 'sid-L', 'local', '')
        self.wait("document.querySelectorAll('#flows .row').length === 2")
        self.js("document.querySelectorAll('#flows .row')[1].click()")
        self.wait("document.querySelectorAll('#flow-canvas .dg-box').length === 1")
        self.assertEqual(self.box_corner('L'), (145, 103))                  # 画布 400×260 的正中
        self.assertEqual(self.js("document.querySelectorAll('#flow-canvas .dg-arrow').length"), 0)

    def test_three_members_stand_on_a_circle_from_the_top(self):
        self.store.register('B', 'sid-B', 'local', '')
        self.store.add_edge('A', 'B')
        self.store.add_edge('B', 'C')                                      # A、B、C 两两互接：一个三人工作流
        self.wait("document.querySelector('#flows .row .row-name').textContent === 'A、B、C'")
        self.js("document.querySelector('#flows .row').click()")
        self.wait("document.querySelectorAll('#flow-canvas .dg-arrow').length === 6")
        # 按名字排序，从正上方起顺时针围一圈（半径 100）：A 在顶上，B 在右下，C 在左下
        self.assertEqual({n: self.box_corner(n) for n in 'ABC'}, {'A': (145, 3), 'B': (232, 153), 'C': (58, 153)})
        # A、C 这一对竖着排（名字小的在上）：名字小的那根让到左边，另一根让到右边
        self.assertEqual((self.end('A', 'C', 'sx'), self.end('C', 'A', 'sx'), self.end('A', 'C', 'sy')), ('-4.5', '4.5', '0'))

    def test_a_new_message_lights_its_arrow_then_leaves_a_trail(self):
        self.store.deliver('C', msg('m1', 'A', '现在几点？', now()))
        self.wait("document.querySelector('#flow-canvas .dg-arrow[data-from=\"A\"][data-to=\"C\"]').getAttribute('class').includes('lit')")
        self.assertEqual(self.arrow('C', 'A'), 'dg-arrow')                  # 反方向没亮、也没留痕
        self.wait("document.querySelector('#flow-canvas .dg-arrow[data-from=\"A\"][data-to=\"C\"]').getAttribute('class') === 'dg-arrow trail'",
                  timeout=8)
        self.store.deliver('A', msg('a1', 'C', '10 点', now()))
        self.wait("document.querySelector('#flow-canvas .dg-arrow[data-from=\"C\"][data-to=\"A\"]').getAttribute('class').includes('lit')")
        self.assertEqual(self.arrow('A', 'C'), 'dg-arrow trail')           # 第一根已经暗成留痕，不受第二根影响

    def test_stale_and_link_messages_light_nothing(self):
        self.store.deliver('C', msg('old', 'A', '很久以前的话', now() - 60))        # 10 秒前的：只留痕，不闪
        self.wait("document.getElementById('flow-messages').textContent.includes('很久以前')")
        self.assertEqual(self.arrow('A', 'C'), 'dg-arrow trail')
        self.store.deliver('A', msg('n2', 'link', '能力已更新', now(), kind='notice'))   # link 的通知：不点亮任何箭头
        self.store.deliver('A', msg('b2', 'link', '退回：没接线', now(), kind='bounce'))
        self.wait("document.getElementById('flow-messages').textContent.includes('退回')")
        self.assertEqual((self.arrow('A', 'C'), self.arrow('C', 'A')), ('dg-arrow trail', 'dg-arrow'))

    def test_a_one_way_wire_draws_one_arrow(self):
        self.store.register('B', 'sid-B', 'local', '')
        self.store.add_edge('A', 'B', one_way=True)                        # A → B，单向；B 并进了 A、C 的工作流
        self.wait("document.querySelector('#flows .row .row-name').textContent === 'A、B、C'")
        self.wait("document.getElementById('pane-workflow').hidden")       # 原来选中的编号没了：右栏回到提示，不替人选别的
        self.js("document.querySelector('#flows .row').click()")           # 重新选中并出来的这个
        self.wait("document.querySelectorAll('#flow-canvas .dg-arrow').length === 3")
        self.assertEqual(self.js("document.querySelector('#flow-canvas .dg-arrow[data-from=\"B\"][data-to=\"A\"]')"), None)
        self.assertEqual(self.js("document.querySelectorAll('#flow-canvas .dg-box').length"), 3)


class TestBridgeView(UiChromeCase):
    """桥接页：状态条、话题、问答记录、最近事件；开关先弹确认框再 POST。"""

    def setUp(self):
        self.start_ui()
        for name in ('workbuddy', 'workbuddy-gw'):
            self.store.register(name, 'link-bridge-' + name, 'local', '桥', harness='workbuddy')
        self.gw_port = free_port()                 # 拿了号不用：此刻没人听的端口
        write_json(self.store.root / 'bridge.json', {'workbuddy': True, 'port': self.gw_port})
        write_json(self.store.root / 'bridge-conv.json', {'c1': {'title': 'Python 冒泡排序', 'ts': 1.0}})
        (self.store.log_dir / 'bridge.log').write_text(
            '2026-12-02 09:48:46 回答失败：q9（CDPError）\n2026-12-02 17:16:41 桥线程启动\n', encoding='utf-8')
        self._ask('q1', 'c1', '你好，请简单介绍一下你自己', 1000.0)
        self._answer('a1', 'q1', '你好！我是 WorkBuddy', 1005.0)
        self._ask('q2', 'c2', '你好', 2000.0)
        self._answer('a2', 'q2', bridge.ERR_SELECTORS, 2001.0)              # 答失败
        self._ask('q3', 'c2', '再来一次', 3000.0)                           # 还在等回答

    def _ask(self, mid, conv, q, ts):
        self.store.deliver('workbuddy', msg(mid, 'workbuddy-gw', json.dumps({'conv': conv, 'q': q, 'ctx': ''}), ts, kind='ask'))
        self.store.poll_inbox('workbuddy')

    def _answer(self, mid, reply_to, body, ts):
        self.store.deliver('workbuddy-gw', msg(mid, 'workbuddy', body, ts, kind='answer', reply_to=reply_to))
        self.store.poll_inbox('workbuddy-gw')

    def open_bridge(self):
        self.open_ui()
        self.click('#tab-bridge')
        self.wait("!document.getElementById('pane-bridge').hidden && document.querySelectorAll('#topics .row').length === 2")

    def test_topics_qa_and_the_status_strip(self):
        self.open_bridge()
        self.assertNotIn('workbuddy', self.js("document.getElementById('contacts').textContent"))   # 桥身份不进通讯录
        self.assertEqual(self.texts('#topics .row .row-name'), ['你好（没起标题）', 'Python 冒泡排序'])   # 最近有问话的在前
        self.assertEqual(self.js("document.getElementById('topics-title').textContent"), '话题')
        self.assertFalse(self.js("document.getElementById('topics-title').hidden"))
        self.js("document.querySelectorAll('#topics .row')[0].click()")
        self.wait("document.getElementById('bridge-title').textContent === '你好'")
        self.assertEqual(self.js("document.getElementById('bridge-sub').textContent"), 'ZCode 会话 c2　⇄　WorkBuddy 话题')
        self.assertEqual(self.js("document.querySelectorAll('#bridge-qa .turn.q').length"), 2)
        failed = self.js("[...document.querySelectorAll('#bridge-qa .turn.a')].map((n) => n.getAttribute('class') + '|' + n.querySelector('.turn-body').textContent)")
        self.assertEqual(failed, ['turn a failed|' + bridge.ERR_SELECTORS])          # 答失败：红字
        self.assertIn('等回答…', self.js("document.querySelector('#bridge-qa .waiting').textContent"))
        self.assertEqual(self.js("document.getElementById('bridge-pill').textContent"), '开')
        self.assertEqual(self.js("document.getElementById('bridge-net').textContent"),
                         '网关 127.0.0.1:%d 没在听' % self.gw_port)
        self.assertEqual(self.js("document.getElementById('bridge-last').textContent"), '最近活动 12-02 17:16')
        self.assertEqual(self.texts('#bridge-event-lines .line'),
                         ['2026-12-02 09:48:46 回答失败：q9（CDPError）', '2026-12-02 17:16:41 桥线程启动'])
        self.assertFalse(self.js("document.getElementById('bridge-hint').hidden"))     # 配置开着、网关没在听：对不上，有提示
        self.assertEqual(self.js("document.getElementById('bridge-toggle').textContent"), '停用')

    def test_toggle_asks_first_then_posts_and_reports_the_outcome(self):
        self.open_bridge()
        self.click('#bridge-toggle')
        self.wait("!document.getElementById('modal').hidden")
        self.assertEqual(self.js("document.querySelector('#modal h2').textContent"), '停用 workbuddy 桥？')
        self.assertEqual(self.texts('#modal .form-sub'),
                         ['① 开关改了配置，要重启 router 才生效；',
                          '② 重启的那几秒里，正在用 workbuddy 模型的会话会断一下；',
                          '③ 消息投递暂停几秒，重启后接着投。'])
        self.js("document.querySelector('#modal .btn').click()")                 # 取消：什么都不发
        self.wait("document.getElementById('modal').hidden")
        self.assertEqual(read_json(self.store.root / 'bridge.json')['workbuddy'], True)
        self.click('#bridge-toggle')
        self.wait("!document.getElementById('modal').hidden")
        self.js("document.querySelector('#modal .btn.primary').click()")          # 确认
        self.wait("!document.getElementById('notice').hidden")
        self.assertEqual(self.js("document.getElementById('notice').textContent"),
                         '已停用 workbuddy 桥，下次启动 router 时生效。')        # 这里 router 不在线：只写配置
        self.assertEqual(read_json(self.store.root / 'bridge.json'), {'workbuddy': False, 'port': self.gw_port})
        self.wait("document.getElementById('bridge-pill').textContent === '关'")   # 下一轮快照上屏
        self.assertEqual(self.js("document.getElementById('bridge-toggle').textContent"), '开启')

    def test_toggle_releases_the_button_without_waiting_for_a_snapshot(self):
        # 标签页在后台时 poll 不发：请求回来后必须自己重画一次，两个按钮不能一直灰着。
        # 让 GET /api/state 永不返回来模拟"没有下一轮快照"：页面用 setInterval(poll) 抓住了原函数，换 window.poll 没用，
        # 换 window.request 才管用——在途的那一轮挂住，之后的轮询见 inFlight 直接返回；POST 照常走原函数。
        # 先等 2.6 秒，让上一轮快照落地之后的下一轮真的挂上去，免得它替页面把按钮放开
        self.open_bridge()
        self.js("(() => { const real = window.request; window.request = (path, options) => "
                "path === '/api/state' ? new Promise(() => {}) : real(path, options); return 0; })()")
        time.sleep(2.6)
        self.click('#bridge-toggle')
        self.wait("!document.getElementById('modal').hidden")
        self.js("document.querySelector('#modal .btn.primary').click()")
        self.wait("!document.getElementById('notice').hidden")
        self.assertFalse(self.js("document.getElementById('bridge-toggle').disabled"))
        self.assertFalse(self.js("document.getElementById('router').disabled"))
