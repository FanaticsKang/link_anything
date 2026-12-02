"""bridge.py 测试：桥框架（假驱动钉接口）——身份时序、认领过滤、串行回信、错误回流、停止收尾，
外加 ask body JSON 协议（parse_ask_body 逐字面量）与对话同步三层（同 conv 续问／换 conv
回切／回切失败降级／新 conv 新建）——假驱动记动作序列钉判定；conv 映射的位置与坏文件兜底
单独钉。run_cli 是真子进程、数据根是 self.tmp（_CliTestBase 夹具）；驱动全用假件（echo／
一调就炸／慢半拍／睡死两秒／记动作），不碰真 WorkBuddy。桥线程与主线程同盘操作：「桥不持
任何 store 锁」由睡死用例钉住。启动时序靠可注入的 sleep 操舵：e2e 里 sleep 第一次被调时跑
run_once（模拟 router 把注册请求落盘）；时序用例里 sleep 只数轮次、数够后置停止事件让
startup 返回。另钉几件：cli 子进程 rc≠0 时响亮记日志（answer 失败不写「回信」当成功）；
自愿接日志的驱动在 _answer_one 里拿到桥的日志函数（降级等事件可回传 bridge.log）；
注册命令带 --harness workbuddy（桥进自己的部门）。
"""
import json
import threading
import time
import unittest

from link import bridge
from link.bridge import (BRIDGE_SID, Bridge, load_conv_map, parse_ask_body,
                         save_conv_map)
from link.router import run_once
from link.store import SERVICE_SID_PREFIX
from link.wbcdp import ConnectError
from tests.test_cli import _CliTestBase


class _Echo:
    """假驱动：钉 driver_factory 的接口——问什么回什么。"""

    def ask(self, q):
        return '回声：' + q


class _Boom:
    """一调就炸的假驱动：钉「非 ask 消息绝不喂给驱动」。"""

    def ask(self, q):
        raise AssertionError('驱动不该被调到：非 ask 消息被喂给了驱动')


class _Sync:
    """记动作序列的假驱动：钉对话同步三层的判定——哪个问题点了新建（new_topic）、
    打进去的原文、回切调了哪个标题、答完读没读标题。switch_ok＝switch_topic 的
    返回值；title＝current_topic_title 的返回值（''＝读不到，桥该用 q 前 30 字兜底）。"""

    def __init__(self, actions, switch_ok=True, title=''):
        self.actions = actions
        self.switch_ok = switch_ok
        self.title = title
        self.log = None

    def ask(self, q, new_topic=True):
        self.actions.append(('ask', q, new_topic))
        return '答：' + q

    def switch_topic(self, title):
        self.actions.append(('switch', title))
        return self.switch_ok

    def current_topic_title(self):
        self.actions.append(('title',))
        return self.title


def _nosleep(_secs=None):
    """不睡的假 sleep（接口按 time.sleep 收一个秒数）。"""


class TestParseAskBody(unittest.TestCase):
    """parse_ask_body 逐字面量：JSON 对象且 conv/q 都是 str → dict（ctx 非 str 按
    '' 收）；其余（非 JSON、非对象、字段缺/类型错）一律 None＝旧语义普通提问。"""

    def test_protocol_body_returns_dict(self):
        self.assertEqual(parse_ask_body('{"conv":"c1","q":"问"}'),
                         {'conv': 'c1', 'q': '问', 'ctx': ''})

    def test_ctx_string_passes_through(self):
        self.assertEqual(parse_ask_body('{"conv":"c","q":"x","ctx":"上下文"}'),
                         {'conv': 'c', 'q': 'x', 'ctx': '上下文'})

    def test_ctx_non_string_degrades_to_empty(self):
        self.assertEqual(parse_ask_body('{"conv":"c","q":"x","ctx":5}'),
                         {'conv': 'c', 'q': 'x', 'ctx': ''})

    def test_non_json_body_returns_none(self):
        self.assertIsNone(parse_ask_body('普通问题'))

    def test_non_object_json_returns_none(self):
        self.assertIsNone(parse_ask_body('[]'))

    def test_missing_fields_return_none(self):
        self.assertIsNone(parse_ask_body('{}'))
        self.assertIsNone(parse_ask_body('{"q":"x"}'))
        self.assertIsNone(parse_ask_body('{"conv":"c"}'))

    def test_wrong_field_types_return_none(self):
        self.assertIsNone(parse_ask_body('{"conv":1,"q":"x"}'))
        self.assertIsNone(parse_ask_body('{"conv":"c","q":["x"]}'))


class TestBridge(_CliTestBase):

    def _ask_in_inbox(self, qid='q1', body='问题'):
        """手工把一条 ask 投进 workbuddy 收件箱（不经 router）。inbox/answer 子进程
        按会话 ID 找 agent，所以先把 workbuddy 用桥身份注册好（幂等：一个测试投
        两问时第二次不再注册）。"""
        if self.store.agent('workbuddy') is None:
            self.store.register('workbuddy', BRIDGE_SID, 'local', '')
        self.store.deliver('workbuddy', {'id': qid, 'kind': 'ask', 'ask': 'a1',
                                         'cap': 'workbuddy问答', 'from': 'A',
                                         'body': body, 'ts': 1})

    def _ask_json(self, qid, conv, q, ctx=''):
        """投一条协议问（body 是 JSON{conv,q,ctx}）。"""
        self._ask_in_inbox(qid=qid, body=json.dumps(
            {'conv': conv, 'q': q, 'ctx': ctx}, ensure_ascii=False))

    def _pending_msgs(self):
        return [json.loads(p.read_text(encoding='utf-8'))
                for p in self.store.pending('msgs')]

    def _log_text(self):
        return (self.tmp / 'log' / 'bridge.log').read_text(encoding='utf-8')

    # ---- 常量（逐字，Global Constraints） ----

    def test_interface_constants(self):
        self.assertEqual(bridge.BRIDGE_HARNESS, 'workbuddy')
        self.assertEqual(bridge.BRIDGE_SID, 'link-bridge-workbuddy')
        self.assertEqual(bridge.GW_HARNESS, 'workbuddy-gw')
        self.assertEqual(bridge.GW_SID, 'link-bridge-workbuddy-gw')
        self.assertEqual(SERVICE_SID_PREFIX, 'link-bridge-')
        self.assertEqual(bridge.AGENT_DESC, '桥接用法：WorkBuddy harness（serve 宿桥）')
        self.assertEqual(bridge.CAP_NAME, 'workbuddy问答')
        self.assertEqual(bridge.CAP_DESC, '把问题转给本机 WorkBuddy 的大模型作答（推理在 WorkBuddy 内完成）')
        self.assertEqual(bridge.POLL_INTERVAL, 2.0)
        self.assertEqual(bridge.BRIDGE_JOIN_TIMEOUT, 190.0)
        self.assertEqual(bridge.ERR_CONNECT, '桥未连上 WorkBuddy（需带调试端口启动）')
        self.assertEqual(bridge.ERR_SELECTORS, '桥选择器失效，需维护')

    # ---- conv 映射 ----

    def test_conv_map_roundtrip_and_location(self):
        save_conv_map(self.store, {'c1': {'title': '话题', 'ts': 1.5}})
        self.assertEqual(load_conv_map(self.store), {'c1': {'title': '话题', 'ts': 1.5}})
        self.assertTrue((self.tmp / 'bridge-conv.json').exists())  # 数据根、文件名逐字

    def test_conv_map_missing_or_bad_file_returns_empty(self):
        self.assertEqual(load_conv_map(self.store), {})             # 没有文件
        (self.tmp / 'bridge-conv.json').write_text('不是 JSON', encoding='utf-8')
        self.assertEqual(load_conv_map(self.store), {})             # 坏 JSON
        (self.tmp / 'bridge-conv.json').write_text('[1,2]', encoding='utf-8')
        self.assertEqual(load_conv_map(self.store), {})             # 合法 JSON 但不是对象

    # ---- 对话同步三层（假驱动记动作序列） ----

    def test_same_conv_second_question_continues_without_new_topic(self):
        # 同 conv 第二问＝续问：不点新建（new_topic=False），原文照打
        self._ask_json('q1', 'c1', '一问')
        self._ask_json('q2', 'c1', '二问')
        actions = []
        b = Bridge(self.store, lambda: _Sync(actions), sleep=_nosleep)
        b.poll_once()
        self.assertEqual(actions,
                         [('ask', '一问', True), ('title',),
                          ('ask', '二问', False)])    # 第二问没点新建
        self.assertEqual(load_conv_map(self.store)['c1']['title'], '一问')  # 兜底＝q 前 30 字
        self.assertIn('续问', self._log_text())
        self.assertEqual({m['reply_to']: m['body'] for m in self._pending_msgs()},
                         {'q1': '答：一问', 'q2': '答：二问'})   # 协议问照常走子进程回信

    def test_switch_conv_with_mapping_switches_topic_then_continues(self):
        # 换 conv 且映射里有 → 点侧栏回切；回切成功后照旧续问（不点新建）
        save_conv_map(self.store, {'c2': {'title': '旧话题', 'ts': 1.0}})
        self._ask_json('q1', 'c1', '一问')
        self._ask_json('q2', 'c2', '二问')
        actions = []
        b = Bridge(self.store, lambda: _Sync(actions), sleep=_nosleep)
        b.poll_once()
        self.assertEqual(actions,
                         [('ask', '一问', True), ('title',),
                          ('switch', '旧话题'),      # 回切调的是映射里的标题
                          ('ask', '二问', False)])   # 回切成功＝续问
        mapping = load_conv_map(self.store)
        self.assertEqual(mapping['c2'], {'title': '旧话题', 'ts': 1.0})  # 回切不改写已有映射
        self.assertEqual(mapping['c1']['title'], '一问')
        self.assertIn('回切', self._log_text())

    def test_switch_failure_degrades_to_new_topic_with_ctx_prefix(self):
        # 回切失败（侧栏没有那个话题）→ 降级：新建话题，打进去的原文带压缩历史前缀（逐字）
        save_conv_map(self.store, {'c2': {'title': '旧话题', 'ts': 1.0}})
        self._ask_json('q1', 'c1', '一问')
        self._ask_json('q2', 'c2', '二问', ctx='压缩的历史')
        actions = []
        b = Bridge(self.store, lambda: _Sync(actions, switch_ok=False), sleep=_nosleep)
        b.poll_once()
        self.assertEqual(actions,
                         [('ask', '一问', True), ('title',),
                          ('switch', '旧话题'),
                          ('ask', '先前对话：\n压缩的历史\n\n二问', True),  # 降级＝新建＋ctx 前缀
                          ('title',)])
        mapping = load_conv_map(self.store)
        self.assertEqual(mapping['c2']['title'], '二问')   # 降级出的新话题顶掉旧条目
        self.assertIn('回切失败', self._log_text())
        self.assertIn('降级', self._log_text())

    def test_new_conv_first_question_without_ctx_asks_new_topic(self):
        # 新 conv 首问（ctx 空）＝新建话题，打进去的就是原文（不带前缀）
        self._ask_json('q1', 'c1', '问')
        actions = []
        b = Bridge(self.store, lambda: _Sync(actions), sleep=_nosleep)
        b.poll_once()
        self.assertEqual(actions, [('ask', '问', True), ('title',)])
        self.assertEqual(load_conv_map(self.store)['c1']['title'], '问')

    def test_new_conv_with_ctx_prefixes_question_verbatim(self):
        # 新 conv 带 ctx：打进去的原文＝「先前对话：\n<ctx>\n\n<q>」逐字
        self._ask_json('q1', 'c1', '问', ctx='背景')
        actions = []
        b = Bridge(self.store, lambda: _Sync(actions), sleep=_nosleep)
        b.poll_once()
        self.assertEqual(actions, [('ask', '先前对话：\n背景\n\n问', True), ('title',)])

    def test_title_read_failure_falls_back_to_first_30_chars(self):
        # 标题读不到（current_topic_title 返回 ''）→ 用 q 前 30 字兜底
        q = '一二三四五六七八九十一二三四五六七八九十一二三四五六七八九十一二三四五'  # 45 字
        self._ask_json('q1', 'c1', q)
        b = Bridge(self.store, lambda: _Sync([]), sleep=_nosleep)
        b.poll_once()
        self.assertEqual(load_conv_map(self.store)['c1']['title'], q[:30])

    def test_title_from_driver_wins_over_fallback(self):
        # 标题读得到（侧栏起了标题）→ 直接写映射，不用 q 兜底
        self._ask_json('q1', 'c1', '问')
        b = Bridge(self.store, lambda: _Sync([], title='自动起的标题'), sleep=_nosleep)
        b.poll_once()
        rec = load_conv_map(self.store)['c1']
        self.assertEqual(rec['title'], '自动起的标题')
        self.assertIsInstance(rec['ts'], float)

    def test_non_json_body_keeps_old_semantics(self):
        # 非 JSON body＝旧语义：原文照打、每问新开、不碰 conv 映射
        self._ask_in_inbox(qid='q1', body='问题一')
        self._ask_in_inbox(qid='q2', body='问题二')
        actions = []
        b = Bridge(self.store, lambda: _Sync(actions), sleep=_nosleep)
        b.poll_once()
        self.assertEqual(actions, [('ask', '问题一', True), ('ask', '问题二', True)])
        self.assertFalse((self.tmp / 'bridge-conv.json').exists())  # 旧语义不写映射
        self.assertIn('旧语义', self._log_text())                   # 每条记日志

    def test_old_semantics_question_clears_current_conv(self):
        # 携带修复（Task 5 复审）：旧语义问每问新开话题、页面话题已换——不清
        # _current_conv 的话，下一条同 conv 协议问会续进错话题（页面当前其实是
        # 旧语义问开的新话题）。协议问→旧语义问→同 conv 协议问：第三问必须走
        # 回切/降级（先 switch、新建），不能续问（续问＝直接 ask(new_topic=False)，
        # 连 switch 都不碰）
        self._ask_json('q1', 'c1', '一问')
        self._ask_in_inbox(qid='q2', body='插一个普通问题')
        self._ask_json('q3', 'c1', '三问')
        actions = []
        b = Bridge(self.store, lambda: _Sync(actions, switch_ok=False), sleep=_nosleep)
        b.poll_once()
        self.assertEqual(actions, [
            ('ask', '一问', True), ('title',),
            ('ask', '插一个普通问题', True),
            ('switch', '一问'),      # 第三问先试回切（映射里有 c1）
            ('ask', '三问', True),   # 回切失败＝降级新建，不是续问（续问会是 False）
            ('title',)])

    # ---- 全回路 e2e ----

    def test_full_loop_e2e(self):
        # 操舵 sleep：第一次被调用时跑 run_once（把注册请求落盘——模拟 router 轮次）
        calls = []

        def steer(_secs=None):
            if not calls:
                calls.append(1)
                run_once(self.store)

        b = Bridge(self.store, lambda: _Echo(), sleep=steer)
        b.startup()      # 注册→（steer 路由）→caps
        rec = self.store.agent('workbuddy')
        self.assertEqual(rec['session_id'], 'link-bridge-workbuddy')
        self.assertEqual(rec['harness'], 'workbuddy')   # 注册命令带 --harness workbuddy
        self.store.register('A', 'sid-A', 'local', '')
        self.store.add_edge('A', 'workbuddy')          # 双向
        self.store.set_caps('workbuddy', [{'name': 'workbuddy问答', 'desc': 'x'}])
        self.store.enqueue_ask('A', 'q1', 'workbuddy问答', '问题', 's1')
        run_once(self.store)                            # 投到 workbuddy 收件箱＋登记
        b.poll_once()                                   # 真子进程认领＋假驱动＋真子进程回信
        run_once(self.store)                            # answer 路由回 A
        self.assertEqual(self.store.inbox_answers('A', 'q1')[0]['body'], '回声：问题')

    # ---- 过滤：非 ask 丢弃，不喂驱动 ----

    def test_non_ask_messages_are_dropped_not_driven(self):
        self.store.register('workbuddy', BRIDGE_SID, 'local', '')
        self.store.deliver('workbuddy', self.store.notice_msg('能力已更新，你现在提供：workbuddy问答'))
        self.store.bounce('workbuddy', '消息无处投递', 'r1')
        b = Bridge(self.store, lambda: _Boom(), sleep=_nosleep)
        b.poll_once()
        # 一条 answer 都没入队；两条非 ask 已被认领进归档（丢弃，不喂驱动）
        self.assertEqual(self._pending_msgs(), [])
        self.assertEqual(self._log_text().count('丢弃非 ask'), 2)

    # ---- 失败要响：驱动异常映射成错误 answer ----

    def test_connect_error_maps_to_err_connect(self):
        self._ask_in_inbox()

        class _Refuse:
            def ask(self, q):
                raise ConnectError('x')

        b = Bridge(self.store, lambda: _Refuse(), sleep=_nosleep)
        b.poll_once()
        msgs = self._pending_msgs()
        self.assertEqual(len(msgs), 1)
        self.assertEqual((msgs[0]['kind'], msgs[0]['from'], msgs[0]['reply_to']),
                         ('answer', 'workbuddy', 'q1'))
        self.assertEqual(msgs[0]['body'], bridge.ERR_CONNECT)

    def test_other_driver_error_maps_to_err_selectors(self):
        self._ask_in_inbox()

        class _Broken:
            def ask(self, q):
                raise RuntimeError('炸了')

        b = Bridge(self.store, lambda: _Broken(), sleep=_nosleep)
        b.poll_once()
        msgs = self._pending_msgs()
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]['reply_to'], 'q1')
        self.assertEqual(msgs[0]['body'], bridge.ERR_SELECTORS)

    # ---- 最小缝：自愿接日志的驱动拿到桥的日志 ----

    def test_driver_receiving_log_gets_bridge_logger(self):
        # 暴露可设 log 属性的驱动在 _answer_one 里被塞进桥的日志函数——
        # 驱动侧的降级等事件由此落进 bridge.log（协议：不暴露就不打扰）
        self._ask_in_inbox()

        class _WantsLog:
            def __init__(self):
                self.log = None

            def ask(self, q):
                if self.log:
                    self.log('驱动侧事件')
                return '答'

        made = _WantsLog()
        b = Bridge(self.store, lambda: made, sleep=_nosleep)
        b.poll_once()
        self.assertEqual(made.log, b._log)            # 拿到的正是桥的日志函数
        self.assertIn('驱动侧事件', self._log_text())  # 经它写确实落进 bridge.log

    # ---- cli 子进程失败要响：rc≠0 记日志，不冒异常、不冒充成功 ----

    def test_answer_subprocess_failure_is_logged(self):
        # answer 子进程必败：编号不合法→cli rc=1、原因在 stderr。此时那条提问
        # 已认领进归档、无补救——响亮记录即可；「回信：n 字」只在 rc＝0 时写
        self.store.register('workbuddy', BRIDGE_SID, 'local', '')
        self.store.deliver('workbuddy', {'id': '不合法!!', 'kind': 'ask', 'ask': 'a1',
                                         'cap': 'workbuddy问答', 'from': 'A',
                                         'body': '问题', 'ts': 1})
        b = Bridge(self.store, lambda: _Echo(), sleep=_nosleep)
        b.poll_once()
        text = self._log_text()
        self.assertIn('cli 子进程失败（answer）', text)
        self.assertIn('提问编号不合法', text)          # stderr 尾部带进了日志
        self.assertNotIn('回信', text)                # 失败不当成功记
        self.assertEqual(self._pending_msgs(), [])    # answer 没入队

    def test_inbox_subprocess_failure_is_logged(self):
        # inbox 子进程必败（桥的会话 ID 没注册过——这里 workbuddy 被另一个会话
        # 注册占着，agent_by_session 找不到本桥 → rc=1）：记一行失败日志后按
        # 现状继续（当空表），不喂驱动；信没被认领，下轮还会再试
        self.store.register('workbuddy', 'sid-other', 'local', '')
        self.store.deliver('workbuddy', {'id': 'q9', 'kind': 'ask', 'ask': 'a1',
                                         'cap': 'workbuddy问答', 'from': 'A',
                                         'body': '问题', 'ts': 1})
        b = Bridge(self.store, lambda: _Boom(), sleep=_nosleep)
        b.poll_once()                                 # 不抛：失败不出队列
        self.assertIn('cli 子进程失败（inbox）', self._log_text())

    # ---- 长中文往返：stdin 百 KB 不截、不坏 ----

    def test_long_cjk_answer_roundtrips_intact(self):
        want = '含"引号"\n换行\n' + '长' * 20000
        self._ask_in_inbox()

        class _Long:
            def ask(self, q):
                return want

        b = Bridge(self.store, lambda: _Long(), sleep=_nosleep)
        b.poll_once()
        msgs = self._pending_msgs()
        self.assertEqual(len(msgs), 1)
        self.assertGreater(len(msgs[0]['body']), 8000)   # 不截在 send/ask 的 8000
        self.assertEqual(msgs[0]['body'], want)          # 引号、换行、两万字逐字一致

    # ---- 停止收尾 ----

    def test_stop_event_prevents_new_claims(self):
        self._ask_in_inbox()
        b = Bridge(self.store, lambda: _Echo(), sleep=_nosleep)
        b.stop()
        b.poll_once()
        # 收件箱原地不动：没认领（未进归档）、没回信（msgs 队列为空）
        self.assertEqual([p.name for p in self.store.inbox_dir('workbuddy').glob('*.json')],
                         ['q1.json'])
        self.assertFalse((self.tmp / 'archive' / 'workbuddy').exists())
        self.assertEqual(self._pending_msgs(), [])

    def test_inflight_answer_finishes_after_stop(self):
        self.store.register('A', 'sid-A', 'local', '')
        self.store.register('workbuddy', BRIDGE_SID, 'local', '')
        self.store.add_edge('A', 'workbuddy')
        self.store.set_caps('workbuddy', [{'name': 'workbuddy问答', 'desc': 'x'}])
        self.store.enqueue_ask('A', 'q1', 'workbuddy问答', '问题', 'm1')
        run_once(self.store)          # m1 → workbuddy 收件箱
        entered = threading.Event()

        class _Slow:
            def ask(self, q):
                entered.set()
                time.sleep(0.3)
                return '慢答：' + q

        b = Bridge(self.store, lambda: _Slow(), sleep=_nosleep)
        t = b.start()
        self.assertTrue(entered.wait(5.0))   # 驱动已入场：此刻这条问答在制
        b.stop()
        b.join(5.0)
        self.assertFalse(t.is_alive())       # 线程已死
        self.assertEqual([m['body'] for m in self._pending_msgs()], ['慢答：问题'])

    # ---- 桥不持任何 store 锁：挂死不阻塞路由 ----

    def test_hung_bridge_does_not_block_routing(self):
        self.store.register('A', 'sid-A', 'local', '')
        self.store.register('workbuddy', BRIDGE_SID, 'local', '')
        self.store.add_edge('A', 'workbuddy')
        self.store.set_caps('workbuddy', [{'name': 'workbuddy问答', 'desc': 'x'}])
        self.store.register('C', 'sid-C', 'local', '')
        self.store.register('D', 'sid-D', 'local', '')
        self.store.add_edge('C', 'D')
        self.store.enqueue_ask('A', 'q1', 'workbuddy问答', '问题', 'm1')
        run_once(self.store)                  # m1 → workbuddy 收件箱
        entered = threading.Event()
        finished = threading.Event()

        class _Hung:
            def ask(self, q):
                entered.set()
                time.sleep(2.0)
                finished.set()
                return '迟到的回答'

        b = Bridge(self.store, lambda: _Hung(), sleep=_nosleep)
        t = b.start()
        self.assertTrue(entered.wait(5.0))    # 桥线程正挂在 m1 上（驱动睡死中）
        self.store.enqueue_msg('C', '普通消息')  # 另一对 agent 的消息
        run_once(self.store)                  # 主线程照常路由——桥不持任何 store 锁
        self.assertEqual([m['body'] for m in self.store.poll_inbox('D')], ['普通消息'])
        self.assertFalse(finished.is_set())   # 上面的路由确实发生在驱动睡死期间
        b.stop()
        b.join(6.0)
        self.assertFalse(t.is_alive())

    # ---- 启动时序：注册确认前不发 caps ----

    def test_caps_not_sent_before_registration_lands(self):
        calls = []
        holder = []

        def count_then_stop(_secs=None):
            # 只数不动的 sleep：数够 3 轮后置停止事件，让 startup 返回
            calls.append(1)
            if len(calls) >= 3:
                holder[0].stop()

        b = Bridge(self.store, lambda: _Echo(), sleep=count_then_stop)
        holder.append(b)
        b.startup()
        # 轮了 3 轮：注册请求入过队（只有一条，没重试），caps 一直没发
        self.assertEqual(len(self.store.pending('regs')), 1)
        self.assertEqual(self.store.pending('caps'), [])
        # 手工把注册落地（名字、会话 ID 都对），再走一遍 startup → caps 请求出现
        self.store.register('workbuddy', BRIDGE_SID, 'local', '')
        b2 = Bridge(self.store, lambda: _Echo(), sleep=_nosleep)
        b2.startup()
        reqs = self.store.pending('caps')
        self.assertEqual(len(reqs), 1)
        req = json.loads(reqs[0].read_text(encoding='utf-8'))
        self.assertEqual(req['name'], 'workbuddy')
        self.assertEqual(req['session_id'], BRIDGE_SID)
        self.assertEqual(req['add'], [{'name': bridge.CAP_NAME, 'desc': bridge.CAP_DESC}])
        # 注册请求里的 desc 与部门（--harness workbuddy）也钉死逐字
        reg = [json.loads(p.read_text(encoding='utf-8'))
               for p in self.store.pending('regs') if p is not None]
        self.assertEqual(reg[0]['desc'], bridge.AGENT_DESC)
        self.assertEqual(reg[0]['harness'], 'workbuddy')

    def test_name_taken_retries_registration(self):
        # 名字被别的会话占着：记日志后重试注册，caps 一直不发
        self.store.register('workbuddy', 'sid-other', 'local', '')
        calls = []
        holder = []

        def count_then_stop(_secs=None):
            calls.append(1)
            if len(calls) >= 2:
                holder[0].stop()

        b = Bridge(self.store, lambda: _Echo(), sleep=count_then_stop)
        holder.append(b)
        b.startup()
        self.assertGreaterEqual(len(self.store.pending('regs')), 2)   # 重试过 ①
        self.assertEqual(self.store.pending('caps'), [])              # ③ 从未发生
        self.assertIn('名字被占', self._log_text())


if __name__ == '__main__':
    unittest.main()
