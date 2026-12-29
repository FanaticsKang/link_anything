"""独立路由的投递、退回、注册裁决、通道通知和崩溃恢复测试。"""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from link import applog, ask, cli, machines
from link.router import (
    decision,
    maybe_notify,
    maybe_scan,
    process_msg,
    process_reg,
    process_topo,
    run_once,
)
from link.store import Store

def make_msg(sender, body='x', mid='m1'):
    return {'id': mid, 'from': sender, 'body': body, 'ts': 1}


def make_reg(name, sid):
    return {'id': 'r1', 'kind': 'reg', 'name': name, 'session_id': sid,
            'machine': 'local', 'desc': '', 'ts': 1}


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
        self.assertIn('未接线', got[0]['body'])
        self.assertIn('B', got[0]['body'])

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
                              '--harness', 'partner'], 'sid-wb1')
        self.assertEqual(rc, 0)
        run_once(self.store)
        self.assertEqual(self.store.agent('wb1')['harness'], 'partner')

    def test_register_cli_without_harness_keeps_old_shape(self):
        # 不给 --harness：入队的请求与裁决后的记录都没有 harness 字段，照旧落 zcode 部门
        rc, _, _ = self._cli(['register', '--name', 'z1', '--desc', '本地'], 'sid-z1')
        self.assertEqual(rc, 0)
        req = json.loads(self.store.pending('regs')[0].read_text(encoding='utf-8'))
        self.assertNotIn('harness', req)
        run_once(self.store)
        self.assertNotIn('harness', self.store.agent('z1'))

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

class TestMaybeNotify(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))

    def test_maybe_notify_throttles_to_interval(self):
        with mock.patch.object(ask, 'notify_stuck', return_value=2) as n:
            state = {}
            self.assertEqual(maybe_notify(self.store, state, ts=100.0), 2)
            self.assertEqual(n.call_count, 1)
            maybe_notify(self.store, state, ts=104.9)
            self.assertEqual(n.call_count, 1)
            maybe_notify(self.store, state, ts=105.0)
            self.assertEqual(n.call_count, 2)

    def test_maybe_notify_survives_internal_error(self):
        with mock.patch.object(ask, 'notify_stuck', side_effect=OSError('盘满了')):
            self.assertEqual(maybe_notify(self.store, {}, ts=100.0), 0)  # 不抛异常


class TestMaybeScan(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))

    def test_maybe_scan_throttles_to_interval(self):
        with mock.patch.object(applog, 'scan', return_value=3) as s:
            state = {}
            self.assertEqual(maybe_scan(self.store, state, ts=100.0), 3)
            self.assertEqual(maybe_scan(self.store, state, ts=104.9), 0)   # 还没到 SWEEP_INTERVAL
            self.assertEqual(s.call_count, 1)
            self.assertEqual(maybe_scan(self.store, state, ts=105.0), 3)
            self.assertEqual(s.call_count, 2)

    def test_maybe_scan_survives_internal_error(self):
        with mock.patch.object(applog, 'scan', side_effect=OSError('盘满了')):
            self.assertEqual(maybe_scan(self.store, {}, ts=100.0), 0)     # 不抛异常
        log = (self.store.log_dir / 'router-errors.log').read_text(encoding='utf-8')
        self.assertIn('应用日志扫描异常', log)


if __name__ == '__main__':
    unittest.main()
