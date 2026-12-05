"""router.py 测试：查出边 fan-out、退回、注册裁决、通道通知、崩溃恢复、serve 挂桥。"""
import contextlib
import io
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from link import bridge, bridgegw, cli, machines, router, sync, wake
from link.bridge import BRIDGE_JOIN_TIMEOUT, BRIDGE_SID, GW_SID
from link.router import (
    decision,
    maybe_sweep,
    process_msg,
    process_reg,
    process_topo,
    run_once,
)
from link.ported import write_json
from link.store import STOP_FILE, Store
from link.wbcdp import WorkBuddyDriver
from tests.test_bridge import _Echo

# 本文件顶部 import link.sync：serve 的用例会在 time.sleep 被 patch 的窗口里触发
# link.sync 的首次 import——类定义捕获的缺省睡函数就会是假 sleep，总管线程拿它连
# 调三次就炸（PytestUnhandledThreadExceptionWarning）。收集期先 import，缺省绑定
# 的就是真 time.sleep
_ = sync.Supervisor   # 显式用一下：标明这行 import 不是手滑


def make_msg(sender, body='x', mid='m1'):
    return {'id': mid, 'from': sender, 'body': body, 'ts': 1}


def make_reg(name, sid):
    return {'id': 'r1', 'kind': 'reg', 'name': name, 'session_id': sid,
            'machine': 'local', 'desc': '', 'ts': 1}


class _FakeService:
    """serve 收尾用例的假桥/假网关（顶替 link.bridge.Bridge / link.bridgegw.Gateway）：
    构造参数照真件收下（真件只在 router._mount 里构造一次）；start/stop/join 记进
    共享 calls（带角色标签，钉顺序）；start 返回假线程，is_alive 由 alive 决定——
    True 表示 join 到点线程还活着（收尾超时），serve 应记日志后照退。"""

    def __init__(self, calls, role, alive=False):
        self.calls = calls
        self.role = role
        self.thread = mock.Mock()
        self.thread.is_alive.return_value = alive

    def start(self):
        self.calls.append((self.role, 'start'))
        return self.thread

    def stop(self):
        self.calls.append((self.role, 'stop'))

    def join(self, timeout=None):
        self.calls.append((self.role, 'join', timeout))


class TestRouter(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        for n in ('A', 'B', 'C', 'D'):
            self.store.register(n, 'sid-' + n, 'local', '')

    # ---- 裁决 ----

    def test_decision_fanout_sorted(self):
        self.store.add_edge('A', 'C', one_way=True)
        self.store.add_edge('A', 'B', one_way=True)
        self.assertEqual(decision(make_msg('A'), self.store), (['B', 'C'], None))

    def test_decision_no_channel(self):
        self.assertEqual(decision(make_msg('D'), self.store), (None, 'no_channel'))

    # ---- 消息处理 ----

    def test_process_msg_delivers_each_target(self):
        self.store.add_edge('A', 'B', one_way=True)
        self.store.add_edge('A', 'C', one_way=True)
        self.assertEqual(process_msg(make_msg('A', '你好', 'm7'), self.store), 2)
        for name in ('B', 'C'):
            got = self.store.poll_inbox(name)
            self.assertEqual([m['id'] for m in got], ['m7'])
            self.assertEqual(got[0]['from'], 'A')
            self.assertEqual(got[0]['body'], '你好')

    def test_process_msg_bounces_without_edge(self):
        self.assertEqual(process_msg(make_msg('D', 'x', 'm9'), self.store), 0)
        got = self.store.poll_inbox('D')
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]['from'], 'link')
        self.assertEqual(got[0]['id'], 'bounce-m9')
        self.assertIn('没有可用的发送通道', got[0]['body'])
        self.assertIn('m9', got[0]['body'])

    # ---- 注册裁决 ----

    def test_process_reg_welcome(self):
        process_reg(make_reg('B', 'sid-B'), self.store)
        self.assertIsNotNone(self.store.agent('B'))
        got = self.store.poll_inbox('B')
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]['kind'], 'welcome')
        self.assertEqual(got[0]['from'], 'link')
        self.assertIn('send --body', got[0]['body'])
        self.assertIn('未接线', got[0]['body'])
        self.assertIn('B', got[0]['body'])

    # ---- R14：欢迎信的钩子命令读安装记录 ----

    def test_welcome_body_uses_installed_hook_paths(self):
        # 有安装记录：欢迎信指到装好的那份，不再把 agent 指回仓库
        with mock.patch('link.remote.hook_paths',
                        return_value=('C:/py/python.exe', 'C:/l/cli.py')):
            body = router._welcome_body('B')
        self.assertIn('C:/py/python.exe "C:/l/cli.py" send --body "<内容>"', body)

    def test_welcome_body_without_record_matches_constants(self):
        # 没有安装记录：正文与改前逐字相同（常量拼出来对）；install_root 指到空目录
        # 保证测试不读真机器的 install.json
        with mock.patch('link.remote.install_root',
                        return_value=Path(self._tmp.name) / 'no-install' / '.link_anything'):
            body = router._welcome_body('B')
        expected = '\n'.join([
            '[link] 欢迎加入 link_anything。你的名字：B。',
            '当前通道状态：未接线，发送会被退回。请操作者为你接线后才能发送。',
            '发消息（盲发，不带收件人，由中心按接线分发）：',
            '%s "%s" send --body "<内容>"' % (router.PY, router.CLI),
            '收取并查看：%s "%s" inbox' % (router.PY, router.CLI),
            '声明能力项（接着你的 agent 才能问你；说明里不要写路径、会话 ID 之类）：',
            '%s "%s" caps --add "查合同=能查合同台账"' % (router.PY, router.CLI),
            '看你能问什么（接线之后，每次你开口都会自动带上清单）：%s "%s" caps' % (router.PY, router.CLI),
            '查询自己的名字与通道方向：%s "%s" me' % (router.PY, router.CLI),
            '其他 agent 发来的消息会以 [link 消息] 开头出现在你的上下文。',
        ])
        self.assertEqual(body, expected)

    def test_welcome_body_uses_the_remote_machine_record(self):
        # R42（真机预演抓到的缺陷）：对面机器上的 agent——欢迎信的五条命令按那台机器
        # 记录里部署时探到的 python 与 cli（原来拼的是中心这边的路径，对面那台机器上
        # 都不存在）。install_root 指到空目录：不读这台机器真实的 install.json
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC',
                                python='C:/r/py/python.exe', cli='C:/r/l/cli.py')
        with mock.patch('link.remote.install_root',
                        return_value=Path(self._tmp.name) / 'no-install' / '.link_anything'):
            body = router._welcome_body('R', machine='OFFICE-PC', store=self.store)
        self.assertIn('C:/r/py/python.exe "C:/r/l/cli.py" send --body "<内容>"', body)
        self.assertIn('C:/r/py/python.exe "C:/r/l/cli.py" inbox', body)
        self.assertIn('C:/r/py/python.exe "C:/r/l/cli.py" caps --add', body)
        self.assertIn('C:/r/py/python.exe "C:/r/l/cli.py" caps', body)
        self.assertIn('C:/r/py/python.exe "C:/r/l/cli.py" me', body)
        self.assertNotIn(router.PY, body)

    def test_welcome_body_keeps_the_center_pair_for_a_local_agent(self):
        # 本机 agent 的欢迎信逐字不变：机器记录在也不看它（install_root 指到空目录＝
        # 本机没装过 link，退回仓库常量那对）
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC',
                                python='C:/r/py/python.exe', cli='C:/r/l/cli.py')
        with mock.patch('link.remote.install_root',
                        return_value=Path(self._tmp.name) / 'no-install' / '.link_anything'):
            body = router._welcome_body('B', machine='local', store=self.store)
        self.assertIn('%s "%s" me' % (router.PY, router.CLI), body)
        self.assertNotIn('C:/r/py/python.exe', body)

    def test_welcome_body_falls_back_to_center_pair_without_a_record(self):
        # 对面机器的记录不在、或缺 python／cli 任一字段：退回中心这一对
        machines.new_machine_record(self.store, 'HOME-PC', 'kang@home')   # 有记录、没装过：字段全空
        with mock.patch('link.remote.install_root',
                        return_value=Path(self._tmp.name) / 'no-install' / '.link_anything'):
            nowhere = router._welcome_body('R', machine='NOWHERE', store=self.store)
            unfilled = router._welcome_body('R', machine='HOME-PC', store=self.store)
        self.assertIn('%s "%s" me' % (router.PY, router.CLI), nowhere)
        self.assertIn('%s "%s" me' % (router.PY, router.CLI), unfilled)

    def test_process_reg_passes_the_request_machine_to_the_welcome(self):
        # process_reg 在注册之后把请求里的 machine 传进去：对面的注册请求落到那台机器的一对
        machines.new_machine_record(self.store, 'OFFICE-PC', 'kang@office-pc')
        machines.update_machine(self.store, 'OFFICE-PC',
                                python='C:/r/py/python.exe', cli='C:/r/l/cli.py')
        with mock.patch('link.remote.install_root',
                        return_value=Path(self._tmp.name) / 'no-install' / '.link_anything'):
            process_reg(dict(make_reg('R', 'sid-R'), machine='OFFICE-PC'), self.store)
        body = self.store.poll_inbox('R')[0]['body']
        self.assertIn('C:/r/py/python.exe "C:/r/l/cli.py" send --body "<内容>"', body)

    def test_process_reg_duplicate_spools(self):
        # 名字被别的会话占用 → 拒绝进 spool
        process_reg(make_reg('B', 'sid-other'), self.store)
        got = self.store.poll_spool('sid-other')
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]['kind'], 'rejection')
        self.assertIn('已被占用', got[0]['body'])
        # 同会话重放 → 按成功处理，不拒绝，欢迎幂等重投
        process_reg(make_reg('B', 'sid-B'), self.store)
        self.assertEqual(self.store.poll_spool('sid-B'), [])
        got = self.store.poll_inbox('B')
        self.assertEqual([m['id'] for m in got], ['welcome-B'])

    def test_process_reg_same_session_second_name_rejected(self):
        # I4：一个会话一个身份——同 sid 换名字注册必须被拒，而不是静默双身份
        process_reg(make_reg('Zed', 'sid-1'), self.store)
        process_reg(make_reg('Alpha', 'sid-1'), self.store)
        self.assertIsNone(self.store.agent('Alpha'))       # 第二个身份不建立
        got = self.store.poll_spool('sid-1')
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]['kind'], 'rejection')
        self.assertIn('Zed', got[0]['body'])               # 拒绝原因指向已有身份

    def test_process_reg_stores_harness(self):
        # 带 harness 的请求：部门落进 agent 记录；老请求不带 harness：落名后没有该字段
        process_reg(dict(make_reg('X', 'sid-X'), harness='wb'), self.store)
        self.assertEqual(self.store.agent('X')['harness'], 'wb')
        process_reg(dict(make_reg('Y', 'sid-Y')), self.store)
        self.assertNotIn('harness', self.store.agent('Y'))

    def test_process_reg_stores_project(self):
        # ui4：带 project 的请求：项目归属落进 agent 记录；老请求不带：没有该字段
        process_reg(dict(make_reg('X', 'sid-X'), project='link_anything'), self.store)
        self.assertEqual(self.store.agent('X')['project'], 'link_anything')
        process_reg(dict(make_reg('Y', 'sid-Y')), self.store)
        self.assertNotIn('project', self.store.agent('Y'))

    # ---- register --harness（task4：--name 路径带部门入队，run_once 后落进记录）----

    def _cli(self, argv, sid):
        """进程内跑一条 cli 命令（环境只留 LINK_DATA 与会话 ID，输出收进 StringIO）：
        --harness 是命令行旗标，得从 cli.main 进来才钉得住。"""
        env = {k: v for k, v in os.environ.items() if k != 'ZCODE_SESSION_ID'}
        env['LINK_DATA'] = str(self.store.root)
        env['ZCODE_SESSION_ID'] = sid
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as e:  # argparse 不认识的旗标：退出码 2，不当成功
                rc = e.code if isinstance(e.code, int) else 1
        return rc, out.getvalue(), err.getvalue()

    def test_register_cli_harness_lands_in_agent_record(self):
        rc, _, _ = self._cli(['register', '--name', 'wb1', '--desc', '服务',
                              '--harness', 'workbuddy'], 'sid-wb1')
        self.assertEqual(rc, 0)
        run_once(self.store)
        self.assertEqual(self.store.agent('wb1')['harness'], 'workbuddy')

    def test_register_cli_without_harness_keeps_old_shape(self):
        # 不给 --harness：入队的请求与裁决后的记录都没有 harness 字段，照旧落 zcode 部门
        rc, _, _ = self._cli(['register', '--name', 'z1', '--desc', '本地'], 'sid-z1')
        self.assertEqual(rc, 0)
        req = json.loads(self.store.pending('regs')[0].read_text(encoding='utf-8'))
        self.assertNotIn('harness', req)
        run_once(self.store)
        self.assertNotIn('harness', self.store.agent('z1'))

    def test_register_cli_harness_conflicts_with_request(self):
        # --harness 与 --request 同给：与 --name/--desc 同款互斥报错，什么都不入队、请求不消费
        rec = self.store.write_request({'kind': 'agent', 'harness': 'wb', 'name': '张三',
                                        'desc': '表单说明', 'caps_mode': 'auto'})
        self.store.claim_requests('wb')
        rc, _, err = self._cli(['register', '--request', rec['id'], '--harness', 'workbuddy'],
                               'sid-new')
        self.assertEqual(rc, 1)
        self.assertEqual(self.store.pending('regs'), [])
        self.assertIsNotNone(self.store.request(rec['id']))
        self.assertIn('--request', err)
        self.assertIn('不能同时使用', err)

    def test_register_cli_rejects_bad_harness(self):
        # 部门名不过 valid_key：与 doorkeeper --harness 同款报错，不入队
        rc, _, err = self._cli(['register', '--name', 'wb2', '--harness', '部门 一'], 'sid-wb2')
        self.assertEqual(rc, 1)
        self.assertEqual(self.store.pending('regs'), [])
        self.assertIn('部门名不合法', err)

    # ---- 通道通知 ----

    def test_process_topo_notices(self):
        self.store.add_edge('A', 'B', one_way=True)
        evt = {'id': 't1', 'kind': 'topo', 'names': ['A', 'B'], 'ts': 1}
        process_topo(evt, self.store)
        a = self.store.poll_inbox('A')
        b = self.store.poll_inbox('B')
        self.assertEqual(a[0]['body'], '你的通道现在是：只能发')
        self.assertEqual(b[0]['body'], '你的通道现在是：只能收')
        self.assertNotIn('B', a[0]['body'])
        self.assertNotIn('A', b[0]['body'])
        # 确定性 id：同一事件重放不产生第二条
        process_topo(evt, self.store)
        self.assertEqual(self.store.poll_inbox('A'), [])

    # ---- run_once 与崩溃恢复 ----

    def test_recover_processing_residue(self):
        self.store.add_edge('A', 'B', one_way=True)
        self.store.enqueue_msg('A', '残留消息')
        path = self.store.pending('msgs')[0]
        self.store.claim(path)  # 模拟 router 认领后崩溃
        self.assertEqual(self.store.reclaim_processing(), 1)
        self.assertEqual(run_once(self.store), 1)
        got = self.store.poll_inbox('B')
        self.assertEqual([m['body'] for m in got], ['残留消息'])
        self.assertEqual(len(list((self.store.processing_dir / 'msgs').glob('*.json'))), 0)

    def test_run_once_full_cycle_deletes_processing(self):
        self.store.add_edge('A', 'B', one_way=True)
        self.store.enqueue_msg('A', 'x')
        self.assertEqual(run_once(self.store), 1)
        self.assertEqual(len(list((self.store.processing_dir / 'msgs').glob('*.json'))), 0)
        self.assertEqual([m['body'] for m in self.store.poll_inbox('B')], ['x'])

    def test_run_once_empty_returns_zero(self):
        self.assertEqual(run_once(self.store), 0)

    def test_run_once_quarantines_corrupt_message(self):
        # I2：坏消息不得让 router 崩溃循环（reclaim 回队→再崩）——隔离+记日志，
        # 后续好消息照常处理
        self.store.add_edge('A', 'B', one_way=True)
        bad = self.store.queue_dir / 'msgs' / 'bad.json'
        bad.write_text('根本不是 JSON', encoding='utf-8')
        count = run_once(self.store)  # 不得抛异常
        self.assertEqual(count, 0)
        self.assertTrue((self.store.quarantine_dir / 'msgs' / 'bad.json').exists())
        self.assertFalse(bad.exists())
        self.store.enqueue_msg('A', '好消息')
        self.assertEqual(run_once(self.store), 1)
        self.assertEqual([m['body'] for m in self.store.poll_inbox('B')], ['好消息'])
        log = (self.store.log_dir / 'router-errors.log').read_text(encoding='utf-8')
        self.assertIn('bad.json', log)

    def test_run_once_notes_deleted_queue_items(self):
        # 同步接线（Task 8）：msgs/regs/caps 的正本在对面上，中心消费掉就记待删，
        # 下一轮同步删对面的那份；topo/ 不镜像，不记
        self.store.add_edge('A', 'B', one_way=True)
        msg = self.store.enqueue_msg('A', 'x')
        machines.set_sync_state(self.store, 'OFFICE-PC',
                                {'listing': {'queue/msgs/%s.json' % msg['id']: 'h'}})
        self.assertEqual(run_once(self.store), 1)
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_del'],
                         ['queue/msgs/%s.json' % msg['id']])
        evt = self.store.enqueue_topo(['A'])
        machines.set_sync_state(self.store, 'OFFICE-PC',
                                {'listing': {'queue/topo/%s.json' % evt['id']: 'h'}})
        self.assertEqual(run_once(self.store), 1)
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_del'], [])

    # ---- 唤醒巡检 ----

    def test_maybe_sweep_throttles_to_interval(self):
        calls = []
        with mock.patch.object(wake, 'sweep', side_effect=lambda s, ts, on_bad=None: calls.append(ts) or 1):
            state = {}
            self.assertEqual(maybe_sweep(self.store, state, ts=100.0), 1)
            self.assertEqual(maybe_sweep(self.store, state, ts=104.9), 0)
            self.assertEqual(maybe_sweep(self.store, state, ts=105.0), 1)
        self.assertEqual(calls, [100.0, 105.0])

    def test_maybe_sweep_survives_corrupt_agent_file(self):
        # A 已由 setUp 注册；Store.register 拒绝重名，这里不能再注册一次
        (self.store.agents_dir / 'A.json').write_text('坏文件', encoding='utf-8')
        self.assertEqual(maybe_sweep(self.store, {}, ts=100.0), 0)     # 不抛异常
        log = (self.store.log_dir / 'router-errors.log').read_text(encoding='utf-8')
        self.assertIn('巡检', log)
        self.assertIn('A.json', log)                                   # 而且报得出是哪个文件

    def test_maybe_sweep_logs_bad_agent_file_hourly(self):
        # I1：坏记录的文件名进日志，同一个文件名每小时最多记一次——否则每 5 秒一条，日志又没有轮转
        (self.store.agents_dir / 'A.json').write_text('坏文件', encoding='utf-8')
        log_path = self.store.log_dir / 'router-errors.log'
        state = {}
        self.assertEqual(maybe_sweep(self.store, state, ts=100.0), 0)
        self.assertEqual(log_path.read_text(encoding='utf-8').count('A.json'), 1)
        maybe_sweep(self.store, state, ts=105.0)
        self.assertEqual(log_path.read_text(encoding='utf-8').count('A.json'), 1)   # 一小时内不重复记
        maybe_sweep(self.store, state, ts=100.0 + 3601.0)
        self.assertEqual(log_path.read_text(encoding='utf-8').count('A.json'), 2)   # 过了一小时再记一次

    def test_maybe_sweep_sweeps_after_clock_rollback(self):
        # M5：回拨后 ts - last 为负，间隔判断不能因此恒真——否则巡检停摆到追平上次的时间戳才恢复
        with mock.patch.object(wake, 'sweep', return_value=1):
            state = {'last_sweep': 100.0}
            self.assertEqual(maybe_sweep(self.store, state, ts=90.0), 1)
        self.assertEqual(state['last_sweep'], 90.0)

    # ---- serve 循环 ----

    def test_serve_sweeps_after_routing_every_round(self):
        calls = []

        def stop(_s):
            if len(calls) >= 4:
                raise KeyboardInterrupt
        store = mock.Mock()
        store.stop_requested.return_value = False
        store.root = Path(self._tmp.name)   # serve 开局读 root/bridge.json 决定挂不挂桥
        with mock.patch.object(router, 'Store', return_value=store), \
                mock.patch.object(router, 'run_once', side_effect=lambda st: calls.append('route')), \
                mock.patch.object(router, 'maybe_sweep', side_effect=lambda st, state: calls.append('sweep')), \
                mock.patch.object(router.time, 'sleep', side_effect=stop):
            router.serve()
        self.assertEqual(calls, ['route', 'sweep'] * 2)   # 每轮各一次，巡检排在路由之后

    def test_serve_clears_stale_stop_flag_on_start(self):
        # 上一次没被消费的停止标记：新进程开局就清掉，不会一启动就退出
        self.store.write_heartbeat()
        write_json(self.store.root / STOP_FILE, {})
        with mock.patch.object(router, 'Store', return_value=self.store), \
                mock.patch.object(router, 'run_once'), \
                mock.patch.object(router, 'maybe_sweep'), \
                mock.patch.object(router.time, 'sleep', side_effect=KeyboardInterrupt):
            router.serve()
            self.assertEqual(router.run_once.call_count, 1)     # 路由了一轮：标记没让它退出
        self.assertFalse(self.store.stop_requested())

    def test_serve_exits_when_stop_requested(self):
        store = mock.Mock()
        store.stop_requested.side_effect = [False, False, True]
        store.root = Path(self._tmp.name)   # serve 开局读 root/bridge.json 决定挂不挂桥
        rounds = []
        # sleep 只睡得着两次：停止检查坏掉时要失败，不能挂死
        with mock.patch.object(router, 'Store', return_value=store), \
                mock.patch.object(router, 'run_once', side_effect=lambda s: rounds.append(1)), \
                mock.patch.object(router, 'maybe_sweep'), \
                mock.patch.object(router.time, 'sleep', side_effect=[None, None, KeyboardInterrupt]):
            router.serve()
        self.assertEqual(len(rounds), 2)                   # 第三轮开头看到标记，不再路由
        self.assertEqual(store.clear_stop.call_count, 2)   # 开局一次，退出前一次

    def test_serve_stop_flag_oserror_propagates_unlogged(self):
        # 查、删停止标记的 OSError 在内层 try 之外：不被单轮异常处理吞掉、不进日志，原样让 serve() 退出。
        # 正确的实现碰不到 sleep；吞掉这个异常的退化会让循环转个不停——第三次睡就打断，测试失败而不是挂死。
        # 总管换成假件（照上一条用例的手法）：Mock store 上的扫描会抛、而总管现在把自己的
        # 异常记进同一份日志（B 组④a）——那不是这条用例要断言的东西
        store = mock.Mock()
        store.stop_requested.side_effect = PermissionError('看不了目录')
        store.root = Path(self._tmp.name)   # serve 开局读 root/bridge.json 决定挂不挂桥
        with mock.patch.object(router, 'Store', return_value=store), \
                mock.patch('link.sync.Supervisor', mock.Mock()), \
                mock.patch.object(router, 'run_once'), \
                mock.patch.object(router, 'maybe_sweep'), \
                mock.patch.object(router, '_log_router_error') as log, \
                mock.patch.object(router.time, 'sleep', side_effect=[None, None, KeyboardInterrupt]):
            with self.assertRaises(PermissionError):
                router.serve()
        log.assert_not_called()

    def test_serve_starts_and_stops_sync_supervisor(self):
        # Task 9：serve 在 _mount 之后挂同步总管（store 收对、start 各一次），退出
        # 收尾时最先 stop（停止标记路径的退出也必须走到）。serve 里 from link import
        # sync 再点取 sync.Supervisor——patch link.sync.Supervisor 才拦得住
        calls = []

        class _FakeSupervisor:
            def __init__(self, store):
                calls.append(('init', store))

            def start(self):
                calls.append('start')
                return mock.Mock()

            def stop(self):
                calls.append('stop')

        store = mock.Mock()
        store.stop_requested.side_effect = [False, True]
        store.root = Path(self._tmp.name)   # serve 开局读 root/bridge.json 决定挂不挂桥
        with mock.patch.object(router, 'Store', return_value=store), \
                mock.patch('link.sync.Supervisor', _FakeSupervisor), \
                mock.patch.object(router, 'run_once'), \
                mock.patch.object(router, 'maybe_sweep'), \
                mock.patch.object(router.time, 'sleep', side_effect=[None, KeyboardInterrupt]):
            router.serve()
        self.assertEqual(calls, [('init', store), 'start', 'stop'])

    # ---- serve 挂载（Task 8：bridge.json 宽容读＋挂桥与网关＋退出收尾） ----

    def test_bridge_on_tolerant_read(self):
        # 宽容读：没有文件、坏 JSON、不是对象、workbuddy 不真——一律按关；真才开
        self.assertFalse(router._bridge_on(self.store))                # 没有文件
        (self.store.root / 'bridge.json').write_text('根本不是 JSON', encoding='utf-8')
        self.assertFalse(router._bridge_on(self.store))                # 坏 JSON
        write_json(self.store.root / 'bridge.json', ['不是映射'])
        self.assertFalse(router._bridge_on(self.store))                # 不是对象
        write_json(self.store.root / 'bridge.json', {'workbuddy': None})
        self.assertFalse(router._bridge_on(self.store))                # 不真：按关
        write_json(self.store.root / 'bridge.json', {'workbuddy': True})
        self.assertTrue(router._bridge_on(self.store))                 # 开

    def test_bridge_port_default_and_tolerant(self):
        self.assertEqual(router._bridge_port(self.store), 8765)        # 没有文件：默认
        write_json(self.store.root / 'bridge.json', {'workbuddy': True, 'port': 9999})
        self.assertEqual(router._bridge_port(self.store), 9999)        # 给了就用
        write_json(self.store.root / 'bridge.json', {'port': '不是数字'})
        self.assertEqual(router._bridge_port(self.store), 8765)        # 类型怪：默认

    def test_mount_off_missing_or_bad_constructs_nothing(self):
        # 关着的四种形状（没有文件、坏 JSON、不是对象、显式关）：一个类都不构造
        with mock.patch('link.bridge.Bridge') as bcls, \
                mock.patch('link.bridgegw.Gateway') as gcls:
            self.assertIsNone(router._mount(self.store))               # 没有文件
            (self.store.root / 'bridge.json').write_text('坏 JSON', encoding='utf-8')
            self.assertIsNone(router._mount(self.store))               # 坏 JSON
            write_json(self.store.root / 'bridge.json', ['不是映射'])
            self.assertIsNone(router._mount(self.store))               # 不是对象
            write_json(self.store.root / 'bridge.json', {'workbuddy': False})
            self.assertIsNone(router._mount(self.store))               # 显式关
        bcls.assert_not_called()
        gcls.assert_not_called()

    def test_mount_on_constructs_bridge_and_gateway(self):
        # 开着：构造 Bridge（store＋真驱动工厂）与 Gateway（bridge.json 的端口）；
        # 只构造不启动——启动是 serve 的事
        write_json(self.store.root / 'bridge.json', {'workbuddy': True, 'port': 9999})
        with mock.patch('link.bridge.Bridge') as bcls, \
                mock.patch('link.bridgegw.Gateway') as gcls:
            mounted = router._mount(self.store)
        b, gw = mounted
        self.assertIs(b, bcls.return_value)
        self.assertIs(gw, gcls.return_value)
        self.assertIs(bcls.call_args.args[0], self.store)
        self.assertIsInstance(bcls.call_args.args[1](), WorkBuddyDriver)  # 真驱动工厂：一问一新实例
        self.assertIs(gcls.call_args.args[0], self.store)
        self.assertEqual(gcls.call_args.kwargs['port'], 9999)             # 端口来自 bridge.json
        bcls.return_value.start.assert_not_called()
        gcls.return_value.start.assert_not_called()

    def _run_serve_until_stop(self, calls, made, bridge_alive=False, gw_alive=False):
        """起一次 serve（真数据根、bridge.json 开着 port 9999）：run_once 首调即写停止
        标记，第二轮开头认到标记退出；sleep 只睡得着一次——停止标记逻辑坏掉时靠
        第二次睡的 KeyboardInterrupt 失败，不让用例挂死。桥与网关都换成假件，假线程
        join 后是否还活着由 *_alive 决定（收尾超时用例钉日志）。返回 run_once 的 spy。"""

        def bridge_cls(store, driver_factory):
            made['store'] = store
            made['driver_factory'] = driver_factory
            made['bridge'] = _FakeService(calls, 'bridge', alive=bridge_alive)
            return made['bridge']

        def gw_cls(store, port=8765):
            made['gw_port'] = port
            made['gateway'] = _FakeService(calls, 'gateway', alive=gw_alive)
            return made['gateway']

        write_json(self.store.root / 'bridge.json', {'workbuddy': True, 'port': 9999})
        with mock.patch.object(router, 'Store', return_value=self.store), \
                mock.patch('link.bridge.Bridge', bridge_cls), \
                mock.patch('link.bridgegw.Gateway', gw_cls), \
                mock.patch.object(router, 'run_once',
                                  side_effect=lambda s: write_json(self.store.root / STOP_FILE, {})) as spy, \
                mock.patch.object(router, 'maybe_sweep'), \
                mock.patch.object(router.time, 'sleep', side_effect=[None, KeyboardInterrupt]):
            router.serve()
        return spy

    def test_serve_mounts_and_stops_bridge_and_gateway_on_exit(self):
        calls, made = [], {}
        spy = self._run_serve_until_stop(calls, made)
        self.assertEqual(spy.call_count, 1)                        # 第二轮开头看到停止标记，只路由了一轮
        self.assertIs(made['store'], self.store)
        self.assertIsInstance(made['driver_factory'](), WorkBuddyDriver)   # serve 挂的是真驱动工厂
        self.assertEqual(made['gw_port'], 9999)                    # 网关端口来自 bridge.json
        self.assertEqual(router.GW_JOIN_TIMEOUT, 10.0)             # 网关收尾快：join 上限 10 秒
        # 挂进 serve：两个线程都 start；退出收尾：网关先收（HTTP 收尾快），桥后收
        # （在制的那条问答照常答完），各自的 join 都有上限
        self.assertEqual(calls, [
            ('bridge', 'start'), ('gateway', 'start'),
            ('gateway', 'stop'), ('gateway', 'join', router.GW_JOIN_TIMEOUT),
            ('bridge', 'stop'), ('bridge', 'join', BRIDGE_JOIN_TIMEOUT)])
        # 假线程 join 后已不在：正常收尾不记 router-errors.log
        self.assertFalse((self.store.log_dir / 'router-errors.log').exists())

    def test_serve_logs_when_join_times_out(self):
        # join 到上限线程还活着：各记 log/router-errors.log 后照退（守护线程保证进程能退）
        calls, made = [], {}
        spy = self._run_serve_until_stop(calls, made, bridge_alive=True, gw_alive=True)
        self.assertEqual(spy.call_count, 1)
        log = (self.store.log_dir / 'router-errors.log').read_text(encoding='utf-8')
        self.assertIn('网关收尾超时', log)
        self.assertIn('桥收尾超时', log)

    def test_serve_without_bridge_config_stays_untouched(self):
        # 无 bridge.json：serve 照常起停（停止标记路径不变），桥与网关都不构造
        with mock.patch.object(router, 'Store', return_value=self.store), \
                mock.patch('link.bridge.Bridge') as bcls, \
                mock.patch('link.bridgegw.Gateway') as gcls, \
                mock.patch.object(router, 'run_once',
                                  side_effect=lambda s: write_json(self.store.root / STOP_FILE, {})) as spy, \
                mock.patch.object(router, 'maybe_sweep'), \
                mock.patch.object(router.time, 'sleep', side_effect=[None, KeyboardInterrupt]):
            router.serve()
        bcls.assert_not_called()
        gcls.assert_not_called()
        self.assertEqual(spy.call_count, 1)

    def test_serve_e2e_mounts_real_threads_and_stops_clean(self):
        # serve 真挂一轮（桥与网关都是真件，驱动照 test_bridge 的形状换成假回声）：临时
        # 数据根 bridge.json 开着 port 9999 → serve 起两个真服务线程，注册经自己的
        # run_once 落盘（workbuddy 与 workbuddy-gw 都在）、网关在 9999 端口开局；写
        # 停止标记一轮内退出，两个服务线程都 join 收干净、不记 router-errors.log
        write_json(self.store.root / 'bridge.json', {'workbuddy': True, 'port': 9999})
        made = {}
        real_bridge_cls, real_gw_cls = bridge.Bridge, bridgegw.Gateway

        def bridge_cls(store, driver_factory):
            made['bridge'] = real_bridge_cls(store, lambda: _Echo())   # 假驱动工厂注入
            return made['bridge']

        def gw_cls(store, port=8765):
            made['gateway'] = real_gw_cls(store, port=port)
            return made['gateway']

        serve_thread = threading.Thread(target=router.serve, daemon=True)
        try:
            with mock.patch('link.bridge.Bridge', bridge_cls), \
                    mock.patch('link.bridgegw.Gateway', gw_cls), \
                    mock.patch.dict(os.environ, {'LINK_DATA': str(self.store.root)}):
                serve_thread.start()
                deadline = time.time() + 20.0
                while time.time() < deadline and not (
                        self.store.agent('workbuddy') and self.store.agent('workbuddy-gw')
                        and made.get('gateway') is not None
                        and made['gateway']._serving.is_set()):
                    time.sleep(0.05)
            self.assertIsNotNone(made.get('gateway'), 'serve 没构造网关')
            self.assertTrue(made['gateway']._serving.is_set(), '网关 20 秒内未开局')
            self.assertEqual(made['gateway'].port, 9999)          # 端口来自 bridge.json
            self.assertEqual(self.store.agent('workbuddy')['session_id'], BRIDGE_SID)
            self.assertEqual(self.store.agent('workbuddy-gw')['session_id'], GW_SID)
        finally:
            write_json(self.store.root / STOP_FILE, {})           # 成败都放停止标记，不让 serve 挂死
            serve_thread.join(30.0)
        self.assertFalse(serve_thread.is_alive())               # 停止标记一轮内退出
        self.assertFalse(made['bridge']._thread.is_alive())     # 两个服务线程都收干净
        self.assertFalse(made['gateway']._thread.is_alive())
        self.assertFalse((self.store.log_dir / 'router-errors.log').exists())


if __name__ == '__main__':
    unittest.main()
