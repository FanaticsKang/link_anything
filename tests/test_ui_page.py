"""页面行为测试（第五期）：起真的界面服务，在无头 Chrome 里点页签、读 DOM、往收件箱里放消息——
单文件页面里的逻辑没有别的办法验。一条用例验一处行为；断言只对着页面契约里的 id 与 class。"""
import hashlib
import json
import time
from unittest import mock

from link import anomaly, blobs, ops
from link.ported import now, read_json, write_json
from tests.uichrome import UiChromeCase, free_port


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
        # “话题”小标题是桥接页专属的：桥移除后连同容器一起从页面壳里删掉了
        self.assertEqual(self.js("document.getElementById('topics-title')"), None)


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


class TestHarnessView(UiChromeCase):
    """跨机器那期（Task 13）的页面：⋯ 菜单、状态对话框、新建 harness 表单、进度对话框、
    虚框部门行、横带行、删除确认与删除对话框。流程线程（start_create／start_delete_watch）
    与远端操作（uninstall_remote）全部 patch 掉——同 TestHarnessRoutes 的手法，页面测试
    绝不连真机；pubkeys 也 patch，不碰这台机器真实的 ~/.ssh。"""

    def setUp(self):
        for name in ('start_create', 'start_delete_watch'):
            patcher = mock.patch('link.flows.' + name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        for target, kwargs in (('link.remote.uninstall_remote', {'return_value': True}),
                               ('link.remote.hook_paths', {'return_value': ('C:/py/python.exe', 'C:/l/cli.py')}),
                               ('link.remote.pubkey_choices', {'return_value': ['id_ed25519']})):
            patcher = mock.patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.start_ui()

    # ---- 夹具 ----

    def seed_remote(self, sync='online', reason=None, clock_offset=0.0, last_sync=None, patrol_ago=7):
        """对面机器：OFFICE-PC 上一个 zcode 部门（一个 agent＋值守登记），带同步健康。
        last_patrol 记的是对面时钟写的原值（登记正本在对面写）。"""
        from link import machines
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        self.store.register('r1', 'sid-r1', 'OFFICE-PC', '对面的分身', harness='zcode')
        self.store.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-dk-remote')
        self.store.update_harness_doorkeeper('OFFICE-PC__zcode', last_patrol=now() - patrol_ago)
        machines.update_sync(self.store, 'OFFICE-PC', sync=sync, reason=reason,
                             last_sync=now() - 3 if last_sync is None else last_sync,
                             clock_offset=clock_offset)
        return 'OFFICE-PC'

    def seed_local(self):
        """本机 zcode 部门：两个 agent＋值守登记。"""
        self.store.register('a', 'sid-a', 'local', '甲')
        self.store.register('b', 'sid-b', 'local', '乙')
        self.store.set_harness_doorkeeper('zcode', 'sess-dk')
        self.store.update_harness_doorkeeper('zcode', last_patrol=now() - 5)

    def seed_delete(self):
        """一条在途的删除（绕开 ops.harness_delete：夹具里 agent 还在也照写）。返回请求编号。"""
        rec = self.store.write_request({'kind': 'harness-delete', 'machine': 'local',
                                        'harness': 'zcode', 'token': 'tok-del',
                                        'sessions': ['sid-a', 'sid-b'], 'doorkeeper_sid': 'sess-dk'})
        return rec['id']

    def watch_fetches(self):
        """给 window.fetch 包一层计数（页面只认 request() 这一个出口）——断言某个路径
        发没发过。要在 open_ui() 之后调：导航换执行上下文，包在导航前会被扔掉。"""
        self.js("(() => { window.__fetches = []; const real = window.fetch; "
                "window.fetch = (...a) => { window.__fetches.push(String(a[0])); return real(...a); }; "
                "return 0; })()")

    def fetch_hits(self, path):
        """恰好是这个路径（force 包含 delete 字样，要按整串比）的请求次数。"""
        return self.js("window.__fetches.filter((p) => p === %s).length" % json.dumps(path))

    def count_confirms(self):
        """window.confirm 被问了几次。无头 Chrome 会自动关掉原生对话框（按取消），页面里的
        confirm 一律先换成数数的假件再点按钮。"""
        self.js("(() => { window.__confirms = 0; window.confirm = () => { "
                "window.__confirms += 1; return true; }; return 0; })()")
        return lambda: self.js('window.__confirms')

    def open_dept_menu(self, name):
        """按部门显示名点它的 ⋯（菜单是弹在 body 上的，不在标题栏里）。"""
        idx = self.js("[...document.querySelectorAll('.harness-head')].findIndex("
                      "(h) => h.querySelector('.dept-name').textContent === %s)" % json.dumps(name))
        self.assertGreaterEqual(idx, 0, msg=name)
        self.js("document.querySelectorAll('.harness-head .dept-menu')[%d].click()" % idx)
        self.wait("document.querySelectorAll('.menu-pop .menu-item').length >= 1")

    def click_menu_item(self, label):
        self.js("[...document.querySelectorAll('.menu-pop .menu-item')]"
                ".find((b) => b.textContent === %s).click()" % json.dumps(label))

    def click_modal_button(self, label):
        self.js("[...document.querySelectorAll('#modal button')]"
                ".find((b) => b.textContent === %s).click()" % json.dumps(label))

    def has_modal_button(self, label):
        return self.js("[...document.querySelectorAll('#modal button')]"
                       ".some((b) => b.textContent === %s)" % json.dumps(label))

    def modal_status_values(self):
        return self.texts('#modal .status-value')

    def select_option(self, index, value):
        self.js("(() => { const s = document.querySelectorAll('#modal select')[%d]; "
                "s.value = %s; s.dispatchEvent(new Event('change', {bubbles: true})); return 0; })()"
                % (index, json.dumps(value)))

    def type_text(self, index, text):
        self.js("(() => { const i = document.querySelectorAll('#modal input[type=\"text\"]')[%d]; "
                "i.value = %s; i.dispatchEvent(new Event('input', {bubbles: true})); return 0; })()"
                % (index, json.dumps(text)))

    # ---- ⋯ 菜单与状态对话框 ----

    def test_menu_offers_status_and_delete_only_for_zcode(self):
        self.seed_local()
        self.store.register('x', 'sid-x', 'local', '别的部门', harness='wb')
        self.open_ui()
        # wb 部门只有「状态…」；zcode 部门两项都有。部门默认显示名是机器名（两个部门同名），
        # 按图标的 title（harness：<名>）找 wb 的那个
        self.js("[...document.querySelectorAll('.harness-head')]"
                ".find((h) => (h.querySelector('.dept-logo') || {}).title === 'harness：wb')"
                ".querySelector('.dept-menu').click()")
        self.wait("document.querySelectorAll('.menu-pop .menu-item').length >= 1")
        self.assertEqual(self.texts('.menu-pop .menu-item'), ['状态…'])
        idx = self.js("[...document.querySelectorAll('.harness-head')].findIndex("
                      "(h) => (h.querySelector('.dept-logo') || {}).title !== 'harness：wb')")
        self.assertGreaterEqual(idx, 0)
        self.js("document.querySelectorAll('.harness-head .dept-menu')[%d].click()" % idx)
        self.wait("[...document.querySelectorAll('.menu-pop .menu-item')].length === 2")
        self.assertEqual(self.texts('.menu-pop .menu-item'), ['状态…', '删除 harness'])

    def test_status_dialog_shows_local_basics(self):
        self.seed_local()
        self.open_ui()
        self.open_dept_menu(self.texts('.harness-head .dept-name')[0])
        self.click_menu_item('状态…')
        self.wait("!document.getElementById('modal').hidden")
        self.assertEqual(self.texts('#modal .status-label'), ['机器', '守护会话', '成员', '同步'])
        machine, dk, members, sync = self.modal_status_values()
        self.assertTrue(machine.startswith('本机（'), msg=machine)
        self.assertTrue(dk.startswith('在线 · 最近巡检'), msg=dk)
        self.assertEqual(members, '2 个 agent')
        self.assertEqual(sync, '—')
        self.assertEqual(self.js("document.querySelectorAll('#modal .status-clock').length"), 0)

    def test_status_dialog_shows_remote_sync_health(self):
        name = self.seed_remote()
        self.open_ui()
        self.open_dept_menu(name)
        self.click_menu_item('状态…')
        self.wait("!document.getElementById('modal').hidden")
        machine, dk, _members, sync = self.modal_status_values()
        self.assertEqual(machine, 'OFFICE-PC · kang@office-pc')
        self.assertTrue(dk.startswith('在线 · 最近巡检'), msg=dk)
        self.assertTrue(sync.startswith('正常 · '), msg=sync)          # 「正常 · N 秒前」
        self.assertEqual(self.js("document.querySelectorAll('#modal .status-clock').length"), 0)

    def test_status_dialog_remote_stale_corrects_for_clock_offset(self):
        # R38：对面时钟慢 700 秒、其实 30 秒前刚巡检过——快照补差后不判失联，对话框显示
        # 「在线 · 最近巡检 …」且那一行不带红字（修之前按登记原值判成失联，与相对时间自相矛盾）。
        # 走真服务端：快照、对话框整条路
        name = self.seed_remote(clock_offset=700.0, patrol_ago=730)
        self.open_ui()
        self.open_dept_menu(name)
        self.click_menu_item('状态…')
        self.wait("!document.getElementById('modal').hidden")
        _machine, dk, _members, _sync = self.modal_status_values()
        self.assertTrue(dk.startswith('在线 · 最近巡检'), msg=dk)
        classes = self.js("[...document.querySelectorAll('#modal .status-value')].map((n) => n.className)")
        self.assertNotIn('bad', classes[1])                            # 守护会话那一行不红

    def test_status_dialog_flags_offline_sync_and_clock_drift(self):
        name = self.seed_remote(sync='offline', reason='ssh 超时', clock_offset=400.0)
        self.open_ui()
        self.open_dept_menu(name)
        self.click_menu_item('状态…')
        self.wait("!document.getElementById('modal').hidden")
        _machine, _dk, _members, sync = self.modal_status_values()
        self.assertEqual(sync, '断开 · ssh 超时')                     # 「断开 · <原因>」
        classes = self.js("[...document.querySelectorAll('#modal .status-value')].map((n) => n.className)")
        self.assertIn('bad', classes[-1])                            # 断开那行是红字
        clock = self.js("document.querySelector('#modal .status-clock').textContent")
        self.assertIn('请校时', clock)
        self.assertIn('400', clock)

    # ---- 新建 harness 表单 ----

    def test_create_form_lists_machines_keys_and_fields(self):
        from link import machines
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')   # awaiting_password：不进下拉
        machines.new_machine_record(self.store, 'LAB-PC', 'kang@lab')
        machines.update_machine(self.store, 'LAB-PC', phase='idle')              # 连过又删光的：进下拉
        self.open_ui()
        self.click('#new-dept')
        self.wait("!document.getElementById('modal').hidden")
        self.assertEqual(self.texts('#modal .field-label')[0], '机器')
        machine_opts = self.js("[...document.querySelectorAll('#modal select')[0].options].map((o) => o.textContent)")
        self.assertEqual(machine_opts, ['本机', 'LAB-PC（kang@lab）', '另一台电脑'])
        key_opts = self.js("[...document.querySelectorAll('#modal select')[1].options].map((o) => o.textContent)")
        self.assertEqual(key_opts, ['自动（link 挑第一把）', 'id_ed25519', '新建一把'])
        self.assertNotIn('OFFICE-PC', self.js("document.getElementById('modal').textContent"))
        # 选「另一台电脑」才出现 ssh 目标／端口／密钥三格；换回本机它们收起
        shown = "[...document.querySelectorAll('#modal .new-machine-only')].map((f) => f.hidden)"
        self.select_option(0, 'new')
        self.assertEqual(self.js(shown), [False, False, False])
        self.select_option(0, 'local')
        self.assertEqual(self.js(shown), [True, True, True])

    def test_create_form_blocks_local_duplicate(self):
        self.seed_local()
        self.open_ui()
        self.click('#new-dept')
        self.wait("!document.getElementById('modal').hidden")
        self.assertTrue(self.js("document.querySelector('#modal .btn.primary').disabled"))
        self.assertIn('本机已有 zcode，要先删除才能新建',
                      self.js("document.getElementById('modal').textContent"))

    def test_submit_shows_ghost_row_and_strip_line(self):
        self.open_ui()
        self.watch_fetches()
        self.click('#new-dept')
        self.wait("!document.getElementById('modal').hidden")
        self.select_option(0, 'new')
        self.type_text(0, 'kang@office-pc')
        self.click('#modal .btn.primary')
        self.wait("document.querySelectorAll('.dept-ghost').length === 1")
        # 提交体永远带 machine 与 harness；新电脑带 ssh 目标，没有 machine_id
        self.assertEqual(self.fetch_hits('/api/harness/create'), 1)
        [rec] = self.store.pending_requests()
        self.assertEqual((rec['kind'], rec['machine'], rec['host'], rec['harness']),
                         ('harness', None, 'kang@office-pc', 'zcode'))
        self.start_create.assert_called_once()
        # 虚框部门行：机器名没出来显示「<host> · 连接中」；横带行「建 harness：… － <步>」
        self.assertIn('kang@office-pc · 连接中', self.js("document.querySelector('.dept-ghost').textContent"))
        self.assertEqual(self.texts('#ops-rows .op-kind'), ['建 harness'])
        self.assertTrue(self.js("document.querySelector('#ops-rows .op-name').textContent")
                        .startswith('kang@office-pc · 连接中 － '))
        self.assertTrue(self.js("document.getElementById('modal').hidden"))   # 提交成功：表单关掉

    def test_known_machine_submit_carries_machine_id(self):
        from link import machines
        machines.new_machine_record(self.store, 'LAB-PC', 'kang@lab')
        machines.update_machine(self.store, 'LAB-PC', phase='idle')
        self.open_ui()
        self.watch_fetches()
        self.click('#new-dept')
        self.wait("!document.getElementById('modal').hidden")
        self.select_option(0, 'LAB-PC')
        self.click('#modal .btn.primary')
        self.wait("document.querySelectorAll('.dept-ghost').length === 1")
        [rec] = self.store.pending_requests()
        self.assertEqual((rec['machine'], rec['host']), ('LAB-PC', 'kang@lab'))   # host 从机器记录里带

    def test_submit_rejected_shows_the_error_under_the_form(self):
        # 提交被 400 拒（已有一台新电脑在连接）：应答的 error 用 textContent 落在表单下面的错误行，
        # 表单不关、可以改了再交
        self.store.write_request({'kind': 'harness', 'machine': None, 'harness': 'zcode',
                                  'token': 'tok-other', 'host': 'kang@elsewhere', 'step': 'key', 'note': ''})
        self.open_ui()
        self.click('#new-dept')
        self.wait("!document.getElementById('modal').hidden")
        self.select_option(0, 'new')
        self.type_text(0, 'kang@office-pc')
        self.click('#modal .btn.primary')
        self.wait("document.querySelector('#modal .form-error').hidden === false")
        self.assertEqual(self.js("document.querySelector('#modal .form-error').textContent"),
                         '已有一台新电脑在连接，等它完成或取消')
        self.assertFalse(self.js("document.getElementById('modal').hidden"))   # 表单还开着

    # ---- 进度对话框、取消与重试 ----

    def seed_paste_flow(self):
        """一条停在贴话的本机建 harness 请求（对话要 hook_paths，setUp 里已 patch）。"""
        return self.store.write_request({'kind': 'harness', 'machine': 'local', 'harness': 'zcode',
                                         'token': 'tok-new', 'host': None, 'step': 'paste', 'note': ''})

    def test_progress_dialog_draws_steps_text_and_copy(self):
        self.seed_paste_flow()
        self.open_ui()
        self.js("document.querySelector('.dept-ghost').click()")
        self.wait("!document.getElementById('modal').hidden")
        self.assertTrue(self.js("document.querySelector('#modal h2').textContent").startswith('建 harness：'))
        self.assertEqual(self.texts('#modal .flow-step .flow-step-name'), ['贴话', '就位'])
        self.assertEqual(self.js("document.querySelector('#modal .flow-step').className"), 'flow-step now')
        self.assertIn('doorkeeper-join', self.js("document.querySelector('#modal .flow-text').textContent"))
        self.assertEqual(self.texts('#modal .flow-step .flow-note'), [])   # 没有原因就不显示
        self.assertTrue(self.has_modal_button('复制这段话'))
        self.click_modal_button('复制这段话')                              # 点了不炸（剪贴板失败只吞掉）
        self.assertFalse(self.has_modal_button('重试'))                    # 没失败就没有重试

    def test_progress_dialog_offers_retry_on_failure(self):
        self.store.write_request({'kind': 'harness', 'machine': 'OFFICE-PC', 'harness': 'zcode',
                                  'token': 'tok-new', 'host': 'kang@office-pc', 'step': 'sync',
                                  'failed': 'sync', 'note': 'router 不在线'})
        self.open_ui()
        self.watch_fetches()
        self.js("document.querySelector('.dept-ghost').click()")
        self.wait("!document.getElementById('modal').hidden")
        names = self.texts('#modal .flow-step .flow-step-name')
        self.assertEqual(names, ['连接', '部署', '同步', '贴话', '就位'])   # 五步
        failed = self.js("((document.querySelector('#modal .flow-step.failed') || {}).textContent) || ''")
        self.assertIn('同步', failed)
        self.assertIn('router 不在线', failed)                             # 失败那步的原因
        self.click_modal_button('重试')
        self.wait("!document.querySelector('#modal .flow-step.failed')")   # 重试清掉失败，对话框按新状态重画
        self.assertEqual(self.fetch_hits('/api/harness/retry'), 1)
        self.start_create.assert_called_once()

    def test_retry_double_click_posts_once(self):
        # F5：重试没有在途守卫时，快速双击会对同一条请求起两个流程线程对着跑——
        # 在途时再点无效（同一 tick 里点两下，只发一次 POST）
        self.store.write_request({'kind': 'harness', 'machine': 'OFFICE-PC', 'harness': 'zcode',
                                  'token': 'tok-new', 'host': 'kang@office-pc', 'step': 'sync',
                                  'failed': 'sync', 'note': 'router 不在线'})
        self.open_ui()
        self.watch_fetches()
        self.js("document.querySelector('.dept-ghost').click()")
        self.wait("!document.getElementById('modal').hidden")
        self.js("(() => { const b = [...document.querySelectorAll('#modal button')]"
                ".find((x) => x.textContent === '重试'); b.click(); b.click(); return 0; })()")
        self.wait("!document.querySelector('#modal .flow-step.failed')")
        self.assertEqual(self.fetch_hits('/api/harness/retry'), 1)

    def test_cancel_shows_cancelling_while_the_post_is_in_flight(self):
        # F5：远端机器的取消在 HTTP 线程里同步跑真 ssh（对面不在线时 ConnectTimeout
        # 10 秒起步）——点了先显示一行「正在取消…」，返回后再按结果更新
        self.store.write_request({'kind': 'harness', 'machine': 'OFFICE-PC', 'harness': 'zcode',
                                  'token': 'tok-new', 'host': 'kang@office-pc', 'step': 'sync',
                                  'failed': 'sync', 'note': 'router 不在线'})
        self.open_ui()
        self.watch_fetches()
        self.js("document.querySelector('.dept-ghost').click()")
        self.wait("!document.getElementById('modal').hidden")
        self.js("(() => { const real = window.post; window.post = (p, b) => "
                "new Promise((ok) => setTimeout(() => ok(real(p, b)), 400)); return 0; })()")
        self.click_modal_button('取消')
        self.wait("document.getElementById('modal').textContent.includes('正在取消…')")
        self.wait("!document.getElementById('modal').textContent.includes('正在取消…')")
        self.assertEqual(self.fetch_hits('/api/harness/cancel'), 1)
        self.wait("document.querySelectorAll('.dept-ghost').length === 0")   # 取消照常完成

    def test_force_delete_double_click_posts_once(self):
        # F5：兜底同样带在途守卫（confirm 过了之后，在途时再点无效）
        self.seed_local()
        self.store.write_request({'kind': 'harness-delete', 'machine': 'local',
                                  'harness': 'zcode', 'token': 'tok-del',
                                  'sessions': ['sid-a', 'sid-b'], 'doorkeeper_sid': 'sess-dk'})
        self.open_ui()
        self.watch_fetches()
        confirms = self.count_confirms()
        self.wait("!document.getElementById('modal').hidden")   # 在途删除：加载时自动打开对话框
        self.js("(() => { const b = [...document.querySelectorAll('#modal button')]"
                ".find((x) => x.textContent === '守护会话不在了，直接删记录');"
                " b.click(); b.click(); return 0; })()")
        self.assertEqual(confirms(), 1)                      # confirm 只问一次：第二次点被守卫挡住
        self.wait("document.getElementById('modal').hidden")   # 流程删掉了：对话框自关
        self.assertEqual(self.fetch_hits('/api/harness/delete/force'), 1)

    def test_cancel_removes_the_flow_and_closes_the_dialog(self):
        self.store.write_request({'kind': 'harness', 'machine': 'OFFICE-PC', 'harness': 'zcode',
                                  'token': 'tok-new', 'host': 'kang@office-pc', 'step': 'sync',
                                  'failed': 'sync', 'note': 'router 不在线'})
        self.open_ui()
        self.watch_fetches()
        self.js("document.querySelector('.dept-ghost').click()")
        self.wait("!document.getElementById('modal').hidden")
        self.click_modal_button('取消')
        self.wait("document.getElementById('modal').hidden")
        self.wait("document.querySelectorAll('.dept-ghost').length === 0")   # 流程没了：虚框行跟着消失
        self.assertEqual(self.store.pending_requests(), [])
        self.assertEqual(self.fetch_hits('/api/harness/cancel'), 1)

    def test_cancel_failure_shows_error_and_keeps_dialog_open(self):
        # Task 13 评审：取消的 POST 失败（网络断、status 0）时对话框停在失败态，一句解释
        # 都没有可不行——照 retryFlow 补一行失败反馈、对话框不关
        self.store.write_request({'kind': 'harness', 'machine': 'OFFICE-PC', 'harness': 'zcode',
                                  'token': 'tok-new', 'host': 'kang@office-pc', 'step': 'sync',
                                  'failed': 'sync', 'note': 'router 不在线'})
        self.open_ui()
        self.js("document.querySelector('.dept-ghost').click()")
        self.wait("!document.getElementById('modal').hidden")
        self.js("(() => { window.post = () => Promise.resolve({ok: false, status: 0, data: null}); "
                "return 0; })()")                                       # 注入失败的 post（请求没发出去）
        self.click_modal_button('取消')
        self.wait("document.querySelector('#modal .form-error').hidden === false")
        self.assertEqual(self.js("document.querySelector('#modal .form-error').textContent"),
                         '没取消成，稍后再试')
        self.assertFalse(self.js("document.getElementById('modal').hidden"))   # 对话框不关
        self.assertEqual(len(self.store.pending_requests()), 1)                # 服务端什么都没收到

    def test_copy_button_reports_success_with_a_transient_label(self):
        # Task 13 评审：复制成功要有回音——按钮短暂变「已复制」，约 1.5 秒后复原
        self.seed_paste_flow()
        self.open_ui()
        self.js("document.querySelector('.dept-ghost').click()")
        self.wait("!document.getElementById('modal').hidden")
        self.js("(() => { Object.defineProperty(navigator, 'clipboard', {value: "
                "{writeText: (t) => { window.__copied = t; return Promise.resolve(); }}, "
                "configurable: true}); return 0; })()")
        self.click_modal_button('复制这段话')
        self.wait("document.getElementById('modal').textContent.includes('已复制')")
        self.assertEqual(self.js('window.__copied'),
                         self.js("document.querySelector('#modal .flow-text').textContent"))
        self.wait("document.getElementById('modal').textContent.includes('复制这段话')",
                  timeout=5)                                             # 约 1.5 秒后复原

    def test_copy_failure_leaves_a_hint_and_the_text_alone(self):
        # Task 13 评审：clipboard 缺失或被拒时不能什么都不发生——那段话下面留一行提示，
        # 那段话本身原样在（操作者手动选中一样能复制）
        self.seed_paste_flow()
        self.open_ui()
        self.js("document.querySelector('.dept-ghost').click()")
        self.wait("!document.getElementById('modal').hidden")
        self.js("(() => { Object.defineProperty(navigator, 'clipboard', {value: "
                "{writeText: () => Promise.reject(new Error('denied'))}, "
                "configurable: true}); return 0; })()")
        self.click_modal_button('复制这段话')
        self.wait("document.getElementById('modal').textContent"
                  ".includes('复制失败：请手动选中这段话复制')")
        self.assertIn('doorkeeper-join',
                      self.js("document.querySelector('#modal .flow-text').textContent"))
        self.assertFalse(self.js("document.getElementById('modal').hidden"))

    # ---- 删除：确认、拒绝、在途、兜底 ----

    def test_delete_confirm_lists_agents_and_opens_dialog(self):
        self.seed_local()
        self.open_ui()
        self.watch_fetches()
        confirms = self.count_confirms()
        self.open_dept_menu(self.texts('.harness-head .dept-name')[0])
        self.click_menu_item('删除 harness')
        self.wait("!document.getElementById('modal').hidden")
        asked = confirms()
        self.assertEqual(asked, 1)                                   # 只确认一次
        self.assertTrue(self.js("document.querySelector('#modal h2').textContent")
                        .startswith('删 harness：'))
        self.assertIn('doorkeeper-leave', self.js("document.querySelector('#modal .flow-text').textContent"))
        self.assertTrue(self.has_modal_button('复制这段话'))
        self.assertTrue(self.has_modal_button('守护会话不在了，直接删记录'))
        self.click_modal_button('复制这段话')                              # 复制按钮点了不炸
        # POST 打到了删除上、监视线程起起来了；面板里的部门在 POST 一刻就删空了
        self.assertEqual(self.fetch_hits('/api/harness/delete'), 1)
        self.start_delete_watch.assert_called_once()
        self.assertEqual(self.store.list_agents(), [])

    def test_delete_rejected_shows_notice_without_second_confirm(self):
        self.seed_local()
        self.open_ui()
        self.watch_fetches()
        confirms = self.count_confirms()
        patcher = mock.patch('link.ops.harness_delete',
                             side_effect=ops.Invalid('这个 harness 的删除已经在进行中'))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.open_dept_menu(self.texts('.harness-head .dept-name')[0])
        self.click_menu_item('删除 harness')
        self.wait("!document.getElementById('notice').hidden")
        self.assertEqual(self.js("document.getElementById('notice').textContent"),
                         '这个 harness 的删除已经在进行中')
        self.assertEqual(confirms(), 1)                              # 不弹第二次确认
        self.assertTrue(self.js("document.getElementById('modal').hidden"))   # 对话框不开
        self.assertEqual(self.store.pending_requests(), [])          # 400 的请求一条没写

    def test_inflight_delete_opens_on_load_and_force_wipes_records(self):
        self.seed_local()
        rid = self.seed_delete()
        self.open_ui()
        self.wait("!document.getElementById('modal').hidden")        # 页面加载即自动打开一次
        self.watch_fetches()
        self.count_confirms()                                        # 兜底还要再 confirm 一次
        self.assertIn('doorkeeper-leave', self.js("document.querySelector('#modal .flow-text').textContent"))
        # 点兜底之前没有发过删除（在途的删除直接回到对话框，不重发）
        self.assertEqual(self.fetch_hits('/api/harness/delete'), 0)
        self.click_modal_button('守护会话不在了，直接删记录')          # confirm 换成了真
        self.wait("document.getElementById('modal').hidden")         # 登记与请求都没了：对话框自关
        self.assertIsNone(self.store.doorkeeper_of('zcode'))
        self.assertEqual(self.store.pending_requests(), [])
        self.assertEqual(self.fetch_hits('/api/harness/delete/force'), 1)
        self.assertEqual(self.fetch_hits('/api/harness/delete'), 0)
        self.assertIsNone(self.store.request_any(rid))

    def test_force_failure_shows_error_and_keeps_dialog_open(self):
        self.seed_local()
        self.seed_delete()
        patcher = mock.patch.object(type(self.store), 'clear_harness_doorkeeper', return_value=False)
        patcher.start()                                              # R34：登记被占着没删成
        self.addCleanup(patcher.stop)
        self.open_ui()
        self.wait("!document.getElementById('modal').hidden")
        self.watch_fetches()
        self.count_confirms()                                        # 兜底还要再 confirm 一次
        self.click_modal_button('守护会话不在了，直接删记录')
        self.wait("!document.getElementById('modal').hidden && "
                  "document.querySelector('#modal .form-error').hidden === false")
        self.assertIn('守护会话的登记没删掉', self.js("document.querySelector('#modal .form-error').textContent"))
        self.assertEqual(len(self.store.pending_requests()), 1)      # 请求留在原地
        self.assertEqual(self.fetch_hits('/api/harness/delete/force'), 1)

    def test_force_404_closes_dialog_without_a_snapshot(self):
        self.seed_local()
        rid = self.seed_delete()
        self.open_ui()
        self.wait("!document.getElementById('modal').hidden")
        # 挂住快照：404 之后对话框要靠 POST 自己关，不能等下一轮
        self.js("(() => { const real = window.request; window.request = (path, options) => "
                "path === '/api/state' ? new Promise(() => {}) : real(path, options); return 0; })()")
        time.sleep(2.6)
        self.store.cancel_request(rid)                               # 请求先没了
        self.watch_fetches()
        self.count_confirms()                                        # 兜底还要再 confirm 一次
        self.click_modal_button('守护会话不在了，直接删记录')
        self.wait("document.getElementById('modal').hidden")
        self.assertEqual(self.fetch_hits('/api/harness/delete/force'), 1)

    def test_strip_row_reopens_delete_dialog_without_posting(self):
        self.seed_local()
        self.seed_delete()
        self.open_ui()
        self.wait("!document.getElementById('modal').hidden")
        self.watch_fetches()
        confirms = self.count_confirms()
        # 横带行：「删 harness：<机器> · <harness> － 等守护会话收尾」
        self.assertEqual(self.texts('#ops-rows .op-kind'), ['删 harness'])
        strip = self.js("document.querySelector('#ops-rows .op-name').textContent")
        self.assertIn(' · zcode － 等守护会话收尾', strip)
        self.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))")
        self.wait("document.getElementById('modal').hidden")         # 先把自动打开的对话框关掉
        self.js("document.querySelector('#ops-rows .op-row').click()")   # 点横带行：回到删除对话框
        self.wait("!document.getElementById('modal').hidden")
        self.assertEqual(confirms(), 0)                              # 没有确认，也没有 POST
        self.assertEqual(self.fetch_hits('/api/harness/delete'), 0)
        self.assertEqual(self.fetch_hits('/api/harness/delete/force'), 0)
        # ⋯ → 删除 harness 同样直接回到对话框
        self.open_dept_menu(self.texts('.harness-head .dept-name')[0])
        self.click_menu_item('删除 harness')
        self.wait("!document.getElementById('modal').hidden")
        self.assertEqual(confirms(), 0)
        self.assertEqual(self.fetch_hits('/api/harness/delete'), 0)

    # ---- 添加成员跟着部门走（跨机器那期带入） ----

    def test_agent_form_uses_department_projects_and_machine(self):
        from link import machines
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        write_json(self.store.machines_dir / 'OFFICE-PC' / 'projects.json', {'projects': [
            {'title': '对面项目', 'project_id': '9a441417-c3f7-4639-bf6a-bb65fbc4d3f2',
             'source_server_id': 'local'}]})
        self.seed_remote()
        self.open_ui()
        idx = self.js("[...document.querySelectorAll('.harness-head')].findIndex("
                      "(h) => h.querySelector('.dept-name').textContent === 'OFFICE-PC')")
        self.assertGreaterEqual(idx, 0)
        self.js("document.querySelectorAll('.harness-head .dept-add')[%d].click()" % idx)
        self.wait("!document.getElementById('modal').hidden")
        self.assertEqual(self.texts('#modal select option'), ['默认（不选）', '对面项目'])
        self.type_text(0, 'newkid')
        self.click('#modal .btn.primary')
        self.wait("document.getElementById('modal').hidden")
        [rec] = self.store.pending_requests()
        self.assertEqual((rec['machine'], rec['harness'], rec['name']),
                         ('OFFICE-PC', 'zcode', 'newkid'))           # 请求体带上了部门的 machine


def _sha_of(data):
    return hashlib.sha256(data).hexdigest()


class TestWorkflowFiles(UiChromeCase):
    """工作流页的附件行、进度与失败芯片、左栏预览（设计 §5.11）。"""

    PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)

    def setUp(self):
        self.start_ui()
        self.store.register('A', 'sid-A', 'local', '发送方')
        self.store.register('C', 'sid-C', 'local', '接收方')
        self.store.add_edge('A', 'C')

    def open_workflow(self):
        self.open_ui()
        self.click('#tab-workflow')
        self.wait("document.querySelectorAll('#flows .row').length === 1")
        self.js("document.querySelector('#flows .row').click()")
        self.wait("!document.getElementById('pane-workflow').hidden")

    def hold(self, mid, targets, failed=None):
        entry = {'sha': _sha_of(self.PNG), 'name': 'qr.png', 'size': 24, 'type': 'image/png'}
        rec = {'msg': msg(mid, 'A', '给对面的', 100.0, files=[entry]),
               'ts': 100.0, 'from_machine': 'local', 'targets': targets,
               'failed': failed or {}, 'failed_ts': 100.0}
        write_json(self.store.root / 'holding' / 'msgs' / (mid + '.json'), rec)
        return rec

    def test_attachment_rows_and_the_pending_chip(self):
        self.store.deliver('C', msg('m1', 'A', '二维码在附件里', 100.0,
                                    files=[{'sha': _sha_of(self.PNG), 'name': 'qr.png', 'size': 24,
                                            'type': 'image/png'}]))
        self.open_workflow()
        rows = self.texts('#flow-messages .msg-file')
        self.assertEqual(rows, ['📎 qr.png · 24 B · A → C'])
        self.assertIn('待收', self.texts('#flow-messages .msg .chip'))

    def test_transit_chip_shows_progress_then_the_failed_chip_shows_the_reason(self):
        self.hold('m1', {'C': {'machine': 'local', 'got': []}})
        write_json(self.store.root / 'holding' / 'progress.json',
                   {'local/' + _sha_of(self.PNG): {'size': 24, 'done': 10, 'dir': 'push', 'since': 100.0}})
        self.open_workflow()
        self.assertIn('传输中 10 B / 24 B', self.texts('#flow-messages .msg .chip'))
        # 进度退到 0：芯片跟着变（页面每 2 秒重画一次）
        write_json(self.store.root / 'holding' / 'progress.json',
                   {'local/' + _sha_of(self.PNG): {'size': 24, 'done': 0, 'dir': 'push', 'since': 100.0}})
        self.wait("document.querySelector('#flow-messages .msg .chip').textContent.includes('传输中 0 B / 24 B')")
        # 传失败：红色芯片加原因
        rec = json.loads((self.store.root / 'holding' / 'msgs' / 'm1.json').read_text(encoding='utf-8'))
        rec['targets'] = {}
        rec['failed'] = {'C': '附件没送到 C：那台电脑的磁盘空间不够'}
        rec['failed_ts'] = 100.0
        (self.store.root / 'holding' / 'msgs' / 'm1.json').write_text(
            json.dumps(rec, ensure_ascii=False), encoding='utf-8')
        self.wait("document.querySelector('#flow-messages .msg .chip').textContent.includes('传送失败')")
        self.assertIn('附件没送到 C：那台电脑的磁盘空间不够', self.texts('#flow-messages .msg-file'))

    def test_bodyless_file_message_previews_its_name_in_the_left_list(self):
        self.store.deliver('C', msg('m1', 'A', '', 100.0,
                                    files=[{'sha': _sha_of(self.PNG), 'name': 'setup.exe', 'size': 204800000,
                                            'type': 'application/octet-stream'}]))
        self.open_ui()
        self.click('#tab-workflow')
        self.wait("document.querySelectorAll('#flows .row').length === 1")
        self.assertIn('📎 setup.exe', self.texts('#flows .row')[0])


class TestAnomalyView(UiChromeCase):
    """异常那期（Task 7）：跑不动的 agent 与建不成的请求在通讯录和横带上露出来——红芯片加一行
    原因。账要在 open_ui() 之前记（快照才带着它上屏），部门 ID 一律用 anomaly.dept_of 求，
    不手写 'zcode'。"""

    def setUp(self):
        self.start_ui()
        self.store.register('A', 'sid-A', 'local', '验收提问方')
        self.store.register('C', 'sid-C', 'local', '验收回答方')

    def test_agent_anomaly_shows_chip_and_reason(self):
        dept = anomaly.dept_of(self.store.agent('A'))
        self.store.set_harness_doorkeeper(dept, 'sess_dk')
        anomaly.record(self.store, dept, 'A', 'agent', 'applog', '套餐／额度用尽：额度用尽', time.time())
        self.open_ui()
        self.wait("document.querySelectorAll('#contacts .row').length >= 2")
        self.assertIn('异常', ' '.join(self.texts('#contacts .row .chip')))
        self.assertIn('套餐／额度用尽：额度用尽', ' '.join(self.texts('#contacts .row')))
        # 原因自成一行红字（描述行下面那一行），不在描述行里
        self.assertEqual(self.texts('#contacts .row .row-anomaly'), ['套餐／额度用尽：额度用尽'])

    def test_department_head_counts_anomalous_agents(self):
        dept = anomaly.dept_of(self.store.agent('A'))
        self.store.set_harness_doorkeeper(dept, 'sess_dk')
        anomaly.record(self.store, dept, 'A', 'agent', 'applog', 'x', time.time())
        self.open_ui()
        self.assertIn('异常 1', ' '.join(self.texts('#contacts .harness-head')))

    def test_a_live_page_picks_up_a_new_anomaly(self):
        # 账是页面开着的时候路由器那一轮才记上来的：不刷新也要露面——行的重画判据里得带上那笔账，
        # 否则页面每 2 秒轮询到的新快照会因为「描述/通道/待收/叫不醒都没变」被整行跳过
        dept = anomaly.dept_of(self.store.agent('A'))
        self.store.set_harness_doorkeeper(dept, 'sess_dk')
        self.open_ui()
        self.wait("document.querySelectorAll('#contacts .row').length >= 2")
        self.assertNotIn('异常', ' '.join(self.texts('#contacts .row .chip')))
        anomaly.record(self.store, dept, 'A', 'agent', 'applog', '套餐／额度用尽：后来才记上', time.time())
        self.wait("document.querySelector('#contacts .row .row-anomaly') !== null")
        self.assertIn('异常 1', ' '.join(self.texts('#contacts .harness-head')))

    def test_a_live_page_picks_up_a_request_failure(self):
        # 同上，只是这次在横带与幽灵行上：失败原因后到，红芯片、原因与重发的解禁都要跟着上屏。
        # 用 pending 的请求：claimed 的重发本来就是可点的，只有「还没交值守 + 已经记过失败」这一档
        # 才看得出解禁（req.state !== 'claimed' && !req.failed）
        rec = {'kind': 'agent', 'harness': 'zcode', 'machine': 'local',
               'name': 'new', 'id': 'r9', 'ts': time.time()}
        write_json(self.store.requests_dir / 'pending' / 'r9.json', rec)
        dept = anomaly.dept_of(rec)
        self.store.set_harness_doorkeeper(dept, 'sess_dk')
        self.open_ui()
        self.wait("document.querySelectorAll('#ops-rows .op-row').length === 1")
        self.assertEqual(self.js("document.querySelector('#ops-rows .op-row .op-btn:last-child').disabled"), True)
        self.assertIn('创建请求在途', self.js("document.querySelector('#contacts .row.ghost').textContent"))
        anomaly.record(self.store, dept, 'r9', 'request', 'applog', '套餐／额度用尽：后到', time.time())
        self.wait("document.querySelector('#ops-rows .op-row .op-anomaly') !== null")
        self.assertIn('创建失败', ' '.join(self.texts('#ops-rows .op-row')))
        self.assertEqual(self.js("document.querySelector('#ops-rows .op-row .op-btn:last-child').disabled"), False)
        self.assertIn('套餐／额度用尽：后到', self.js("document.querySelector('#contacts .row.ghost').textContent"))

    def test_failed_request_shows_reason_and_resend_enabled(self):
        rec = {'kind': 'agent', 'harness': 'zcode', 'machine': 'local',
               'name': 'new', 'id': 'r9', 'ts': time.time()}
        write_json(self.store.requests_dir / 'claimed' / 'r9.json', rec)
        dept = anomaly.dept_of(rec)
        self.store.set_harness_doorkeeper(dept, 'sess_dk')
        anomaly.record(self.store, dept, 'r9', 'request', 'applog', '套餐／额度用尽：x', time.time())
        self.open_ui()
        self.wait("document.querySelectorAll('#ops-rows .op-row').length === 1")
        self.assertIn('创建失败', ' '.join(self.texts('#ops-rows .op-row')))
        self.assertIn('套餐／额度用尽：x', ' '.join(self.texts('#ops-rows .op-row')))
        self.assertEqual(self.js("document.querySelector('#ops-rows .op-row .op-btn:last-child').disabled"), False)

    def test_failed_ghost_row_shows_the_reason_instead_of_in_flight(self):
        rec = {'kind': 'agent', 'harness': 'zcode', 'machine': 'local',
               'name': 'new', 'id': 'r9', 'ts': time.time()}
        write_json(self.store.requests_dir / 'claimed' / 'r9.json', rec)
        dept = anomaly.dept_of(rec)
        self.store.set_harness_doorkeeper(dept, 'sess_dk')
        anomaly.record(self.store, dept, 'r9', 'request', 'applog', '套餐／额度用尽：y', time.time())
        self.open_ui()
        self.wait("document.querySelectorAll('#contacts .row.ghost').length === 1")
        text = self.js("document.querySelector('#contacts .row.ghost').textContent")
        self.assertIn('套餐／额度用尽：y', text)
        self.assertNotIn('创建请求在途', text)

    def test_detail_pane_shows_the_reason_and_a_healthy_agent_reads_none(self):
        # spec §5.6 的第四处呈现：详情页那一行。异常的那个看得到原因（账上有刚记的时刻，括号里
        # 跟一句相对时间）；没有账的那个写「无」
        dept = anomaly.dept_of(self.store.agent('A'))
        self.store.set_harness_doorkeeper(dept, 'sess_dk')
        anomaly.record(self.store, dept, 'A', 'agent', 'applog', '套餐／额度用尽：详情页', time.time())
        self.open_ui()
        self.wait("document.querySelectorAll('#contacts .row').length >= 2")
        self.click('#contacts .row[data-pick="A"]')
        self.wait("!document.getElementById('pane-agent').hidden")
        shown = self.js("document.getElementById('agent-anomaly').textContent")
        self.assertIn('套餐／额度用尽：详情页', shown)
        self.assertIn('（', shown)
        self.assertIn('秒前）', shown)
        self.click('#contacts .row[data-pick="C"]')                     # 换一个没记账的：那一行变「无」
        self.wait("document.getElementById('agent-anomaly').textContent === '无'")
        self.assertEqual(self.js("document.getElementById('agent-stuck').textContent"), '否')
