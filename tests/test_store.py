"""store.py 数据层测试：注册表、有向边、三路队列、唤醒请求队列、收件箱、spool、心跳、
请求目录（requests/ 的 pending/claimed 生命周期）。"""
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from link import machines, ops
from link.ported import locked, now, read_json, valid_key, write_json
from link.store import DEFAULT_HARNESS, MAX_BODY, STOP_FILE, Store


class TestStore(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))

    # ---- 注册 ----

    def test_register_and_duplicate_and_reserved(self):
        rec = self.store.register('A', 'sid1', 'local', '会写代码')
        self.assertEqual(rec['name'], 'A')
        self.assertEqual(rec['session_id'], 'sid1')
        with self.assertRaises(ValueError):
            self.store.register('A', 'sid2', 'local', '重名')
        with self.assertRaises(ValueError):
            self.store.register('link', 'sid3', 'local', '保留名')
        with self.assertRaises(ValueError):
            self.store.register('a b', 'sid4', 'local', '非法名')

    def test_register_rejects_double_underscore(self):
        # C1：'__' 是边文件名的分隔符，名字含 '__' 会让路由静默错乱（A__B 接 C
        # 生成 A__B__C.json，out_edges 解析成 B；且 A 的 glob A__* 也误命中）
        with self.assertRaises(ValueError):
            self.store.register('A__B', 'sid-x', 'local', '')
        self.assertEqual(self.store.list_agents(), [])

    def test_agent_by_session(self):
        self.store.register('A', 'sid1', 'local', '')
        self.store.register('B', 'sid2', 'local', '')
        self.assertEqual(self.store.agent_by_session('sid1')['name'], 'A')
        self.assertIsNone(self.store.agent_by_session('nope'))
        self.assertEqual(self.store.agent('B')['name'], 'B')

    def test_register_stores_harness(self):
        # harness 非空时写进记录（部门）；空＝不写字段，推导照旧 zcode
        rec = self.store.register('A', 'sid1', 'local', '会写代码', harness='wb')
        self.assertEqual(rec['harness'], 'wb')
        self.assertEqual(self.store.agent('A')['harness'], 'wb')
        self.store.register('B', 'sid2', 'local', '')
        self.assertNotIn('harness', self.store.agent('B'))

    def test_register_records_project(self):
        # ui4：project（项目归属）非空时写进记录；空＝不写字段，老记录不带
        self.store.register('a1', 'sess_a1', 'local', 'd', 'zcode', project='link_anything')
        self.assertEqual(self.store.agent('a1')['project'], 'link_anything')
        self.store.register('a2', 'sess_a2', 'local', 'd')   # 不带：记录无 'project' 键
        self.assertNotIn('project', self.store.agent('a2'))

    # ---- 拓扑 ----

    def test_channel_directions(self):
        for n in ('A', 'B'):
            self.store.register(n, 'sid-' + n, 'local', '')
        self.store.add_edge('A', 'B', one_way=True)
        self.assertEqual(self.store.channel('A'), 'send')
        self.assertEqual(self.store.channel('B'), 'recv')
        self.store.add_edge('B', 'A')
        self.assertEqual(self.store.channel('A'), 'both')
        self.assertEqual(self.store.channel('B'), 'both')
        self.store.remove_edge('A', 'B')
        self.assertEqual(self.store.channel('A'), 'none')
        self.assertEqual(self.store.channel('B'), 'none')

    def test_out_edges_sorted_fanout(self):
        for n in ('A', 'B', 'C'):
            self.store.register(n, 'sid-' + n, 'local', '')
        self.store.add_edge('A', 'C', one_way=True)
        self.store.add_edge('A', 'B', one_way=True)
        self.assertEqual(self.store.out_edges('A'), ['B', 'C'])
        self.assertEqual(self.store.out_edges('B'), [])

    # ---- 队列 ----

    def test_enqueue_msg_truncates_and_keeps_newlines(self):
        m1 = self.store.enqueue_msg('A', 'x' * 9000)
        self.assertEqual(len(m1['body']), MAX_BODY)
        m2 = self.store.enqueue_msg('A', '行一\n\n行二')
        self.assertEqual(m2['body'], '行一\n\n行二')
        self.assertEqual(m1['from'], 'A')
        self.assertNotIn('to', m1)

    def test_claim_moves_to_processing(self):
        msg = self.store.enqueue_msg('A', 'hi')
        path = self.store.pending('msgs')[0]
        got = self.store.claim(path)
        self.assertEqual(got['id'], msg['id'])
        self.assertIsNone(self.store.claim(path))  # 已被认领
        self.assertTrue((self.store.processing_dir / 'msgs' / (msg['id'] + '.json')).exists())

    def test_reclaim_processing_returns_to_own_queue(self):
        self.store.enqueue_msg('A', 'm')
        self.store.enqueue_reg('N', 'sid9', 'local', '')
        self.store.enqueue_topo(['A'])
        for subdir in ('msgs', 'regs', 'topo'):
            for p in self.store.pending(subdir):
                self.store.claim(p)
        self.assertEqual(self.store.reclaim_processing(), 3)
        self.assertEqual(len(self.store.pending('msgs')), 1)
        self.assertEqual(len(self.store.pending('regs')), 1)
        self.assertEqual(len(self.store.pending('topo')), 1)

    def test_enqueue_reg_carries_harness(self):
        # 请求带上 harness（部门）；空就不写字段，老请求不带
        req = self.store.enqueue_reg('A', 'sid1', 'local', '会写代码', harness='wb')
        self.assertEqual(req['harness'], 'wb')
        self.assertEqual(read_json(self.store.queue_dir / 'regs' / (req['id'] + '.json'))['harness'], 'wb')
        old = self.store.enqueue_reg('B', 'sid2', 'local', '')
        self.assertNotIn('harness', old)
        self.assertNotIn('harness', read_json(self.store.queue_dir / 'regs' / (old['id'] + '.json')))

    def test_enqueue_reg_project_field(self):
        # ui4：project（项目归属）随注册请求入队；空就不写字段
        self.assertIn('project', self.store.enqueue_reg('a1', 'sess_a1', project='changan'))
        self.assertNotIn('project', self.store.enqueue_reg('a2', 'sess_a2'))

    # ---- 投递与收取 ----

    def test_deliver_idempotent(self):
        self.store.register('B', 'sid-B', 'local', '')
        msg = {'id': 'm1', 'from': 'A', 'body': 'x', 'ts': 1}
        self.store.deliver('B', msg)
        self.store.deliver('B', msg)
        self.assertEqual(len(list((self.store.inbox_dir('B')).glob('*.json'))), 1)

    def test_deliver_rejects_unregistered(self):
        # 未注册（agents/<名>.json 不在）不投：跳过写入、log/deliver-drops.log 记一行、返回 False
        # ——删掉的 agent 留下的邮件不能落成孤儿文件；注册后照投；重复投同一 id 幂等
        msg = {'id': 'm1', 'from': 'A', 'body': 'x', 'ts': 1}
        self.assertFalse(self.store.deliver('X', msg))    # 没注册直接投
        self.assertFalse(self.store.inbox_dir('X').exists())
        log = (self.store.log_dir / 'deliver-drops.log').read_text(encoding='utf-8')
        self.assertEqual(len(log.splitlines()), 1)        # 一行，含名字、消息编号与原因
        self.assertIn('X', log)
        self.assertIn('m1', log)
        self.assertIn('未注册', log)
        self.store.register('X', 'sid-X', 'local', '')
        self.assertTrue(self.store.deliver('X', msg))     # 注册后照投
        self.assertTrue((self.store.inbox_dir('X') / 'm1.json').exists())
        self.assertTrue(self.store.deliver('X', msg))     # 重复投同一 id：幂等跳过也算 True
        self.assertEqual(len(list(self.store.inbox_dir('X').glob('*.json'))), 1)
        self.assertEqual(len((self.store.log_dir / 'deliver-drops.log').read_text(
            encoding='utf-8').splitlines()), 1)           # 成功的投递不再记 drop

    def test_deliver_corrupted_record_still_counts(self):
        # 存在性只看 agents/<名>.json 在不在：读不出的坏记录也算注册过，照投不丢
        (self.store.agents_dir / 'Y.json').write_text('坏文件', encoding='utf-8')
        msg = {'id': 'm1', 'from': 'A', 'body': 'x', 'ts': 1}
        self.assertTrue(self.store.deliver('Y', msg))
        self.assertTrue((self.store.inbox_dir('Y') / 'm1.json').exists())
        self.assertFalse((self.store.log_dir / 'deliver-drops.log').exists())

    def test_deliver_no_redelivery_after_poll(self):
        # 已被收取（归档）的消息不得重投——崩溃重放不得造成重复（验收 6）
        self.store.register('B', 'sid-B', 'local', '')
        msg = {'id': 'm1', 'from': 'A', 'body': 'x', 'ts': 1}
        self.store.deliver('B', msg)
        self.assertEqual(len(self.store.poll_inbox('B')), 1)
        self.store.deliver('B', msg)
        self.assertEqual(self.store.poll_inbox('B'), [])

    def test_poll_inbox_archives(self):
        self.store.register('B', 'sid-B', 'local', '')
        for i in range(2):
            self.store.deliver('B', {'id': 'm%d' % i, 'from': 'A', 'body': 'b%d' % i, 'ts': 1})
        got = self.store.poll_inbox('B')
        self.assertEqual([m['id'] for m in got], ['m0', 'm1'])
        self.assertEqual(list((self.store.inbox_dir('B')).glob('*.json')), [])
        self.assertEqual(len(list((self.store.archive_dir('B')).glob('*.json'))), 2)
        self.assertEqual(self.store.poll_inbox('B'), [])

    def test_poll_inbox_concurrent_no_double_claim(self):
        self.store.register('B', 'sid-B', 'local', '')
        for i in range(10):
            self.store.deliver('B', {'id': 'm%d' % i, 'from': 'A', 'body': 'b', 'ts': 1})
        results = []

        def worker():
            results.extend(self.store.poll_inbox('B'))

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        ids = [m['id'] for m in results]
        self.assertEqual(len(ids), 10)
        self.assertEqual(len(set(ids)), 10)
        self.assertEqual(len(list((self.store.archive_dir('B')).glob('*.json'))), 10)

    def test_spool_roundtrip(self):
        msg = {'id': 'sp1', 'from': 'link', 'kind': 'rejection', 'body': '名字被占用', 'ts': 1}
        self.store.spool('sid9', msg)
        got = self.store.poll_spool('sid9')
        self.assertEqual(got, [msg])
        self.assertEqual(self.store.poll_spool('sid9'), [])

    def test_bounce_message_shape(self):
        self.store.register('B', 'sid-B', 'local', '')
        self.store.bounce('B', '原因甲', 'ref-9')
        m = self.store.poll_inbox('B')[0]
        self.assertEqual(m['from'], 'link')
        self.assertEqual(m['id'], 'bounce-ref-9')
        self.assertIn('原因甲', m['body'])
        self.assertIn('ref-9', m['body'])

    # ---- 控制消息 id 确定性（预检裁定：重放幂等） ----

    def test_control_msg_deterministic_ids(self):
        w1 = self.store.welcome_msg('A')
        w2 = self.store.welcome_msg('A')
        self.assertEqual(w1['id'], 'welcome-A')
        self.assertEqual(w1['id'], w2['id'])
        self.assertEqual(w1['from'], 'link')
        self.assertEqual(w1['kind'], 'welcome')
        n = self.store.notice_msg('你的通道现在是：只能发', id='n1')
        self.assertEqual(n['id'], 'n1')
        r = self.store.rejection_msg('拒绝')
        self.assertEqual(r['kind'], 'rejection')

    # ---- 心跳 ----

    def test_router_alive_heartbeat(self):
        self.assertFalse(self.store.router_alive())
        self.store.write_heartbeat()
        self.assertTrue(self.store.router_alive())

    def test_stop_flag_roundtrip(self):
        self.assertFalse(self.store.stop_requested())
        write_json(self.store.root / STOP_FILE, {})
        self.assertTrue(self.store.stop_requested())
        self.store.clear_stop()
        self.assertFalse(self.store.stop_requested())
        self.store.clear_stop()                       # 没有标记时再清一次不出错

    def test_clear_stop_reraises_other_oserror(self):
        # FileNotFoundError 静默；别的 OSError（比如没有权限删）原样抛出，docstring 的承诺要有测试钉住
        write_json(self.store.root / STOP_FILE, {})
        with mock.patch.object(Path, 'unlink', side_effect=PermissionError('不让删')):
            with self.assertRaises(PermissionError):
                self.store.clear_stop()

    # ---- 中文全链路 ----

    def test_json_roundtrip_chinese(self):
        msg = self.store.enqueue_msg('A', '你好，世界\n第二行')
        path = self.store.pending('msgs')[0]
        got = self.store.claim(path)
        self.store.register('B', 'sid-B', 'local', '')
        self.store.deliver('B', got)
        polled = self.store.poll_inbox('B')
        self.assertEqual(polled[0]['body'], '你好，世界\n第二行')
        self.assertEqual(polled[0]['from'], 'A')

    # ---- 唤醒：请求队列、重试状态、值守登记 ----

    def test_register_rejects_invalid_session_id(self):
        # 会话 ID 会被注入值守会话的上下文：只允许 [A-Za-z0-9_-]，连尾随换行也拒
        for bad in ('sid A', 'sid\nX', 'sid\n', '', 'x' * 81):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.store.register('A', bad, 'local', '')
        self.assertEqual(self.store.list_agents(), [])

    def test_wake_request_roundtrip(self):
        self.store.request_wake('A', 'sid-A')
        self.store.request_wake('A', 'sid-A')          # 同名覆盖：一个 agent 同时只有一条
        reqs = self.store.pending_wake()
        self.assertEqual([(r['name'], r['session_id']) for r in reqs], [('A', 'sid-A')])
        self.assertEqual(sorted(reqs[0]), ['name', 'session_id', 'ts'])    # 不含消息内容
        self.assertEqual(len(list(self.store.wake_dir.glob('*.json'))), 1)
        self.assertEqual(self.store.claim_wake(), reqs)
        self.assertEqual(self.store.pending_wake(), [])
        self.assertEqual(self.store.claim_wake(), [])
        self.assertEqual(len(list((self.store.archive_root / 'wake').glob('*.json'))), 1)

    def test_claim_wake_concurrent_no_double_claim(self):
        for n in 'ABCD':
            self.store.request_wake(n, 'sid-' + n)
        results = []

        def worker():
            results.extend(self.store.claim_wake())

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(r['name'] for r in results), ['A', 'B', 'C', 'D'])

    def test_wake_state_roundtrip(self):
        self.assertEqual(self.store.wake_state('A'), {})
        self.store.set_wake_state('A', {'claims': 2, 'claimed_at': 5.0})
        self.assertEqual(self.store.wake_state('A'), {'claims': 2, 'claimed_at': 5.0})
        self.store.clear_wake_state('A')
        self.assertEqual(self.store.wake_state('A'), {})
        self.store.clear_wake_state('A')               # 无文件时静默

    def test_clear_wake_state_notes_deletion_for_listed_paths(self):
        # 同步接线（Task 8）：真删掉了 wakestate 文件才记待删——没删成（文件不在、被占）
        # 不记，不重复记
        machines.set_sync_state(self.store, 'OFFICE-PC',
                                {'listing': {'wakestate/A.json': 'h'}})
        self.store.set_wake_state('A', {'claims': 1})
        self.store.clear_wake_state('A')               # 真删掉了：记待删
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_del'],
                         ['wakestate/A.json'])
        self.store.clear_wake_state('A')               # 文件已不在：不重复记
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_del'],
                         ['wakestate/A.json'])

    def test_heartbeat_survives_corrupt_hb_file(self):
        # Task 2 评审遗留：钩子每个事件都会调 heartbeat——对面支读到坏 JSON 的 hb 文件
        # 按空对象处理，不抛
        write_json(self.store.root / 'machine.json', {'machine': 'OFFICE-PC'})
        self.store.hb_dir.mkdir(parents=True, exist_ok=True)
        (self.store.root / 'hb' / 'bob.json').write_text('{not json', encoding='utf-8')
        self.store.heartbeat('bob')                    # 不抛
        rec = read_json(self.store.root / 'hb' / 'bob.json')
        self.assertIn('last_seen', rec)                # 文件被重建成合法 JSON
        self.assertEqual(self.store.last_poll('bob'), 0.0)   # 缺的键按 0.0 算
        self.store.touch_poll('bob')                   # 不抛
        self.assertIn('last_poll', read_json(self.store.root / 'hb' / 'bob.json'))

    def test_heartbeat_with_tool_writes_both_fields_in_one_go(self):
        # tool=True（PostToolUse）时 last_seen 与 last_tool 一次写盘都落；
        # 「钩子活着」与「模型出活」两个时刻分开记，是异常判定只认后者（见 anomaly.py）
        self.store.register('A', 'sess_a')
        self.store.heartbeat('A', tool=True)
        rec = self.store.agent('A')
        self.assertIsInstance(rec['last_seen'], float)
        self.assertIsInstance(rec['last_tool'], float)

    def test_heartbeat_writes_once(self):
        # 钩子每个事件都走这里（热路径）：读改写只做一次，别写两遍
        self.store.register('A', 'sess_a')
        with mock.patch('link.store.write_json') as w:
            self.store.heartbeat('A', tool=True)
        self.assertEqual(w.call_count, 1)

    def test_heartbeat_without_tool_leaves_last_tool_alone(self):
        # 其余事件（UserPromptSubmit 等）只刷 last_seen，不能把「最后一次工具调用」
        # 抹掉或刷新，否则判不出「钩子在报、模型没动」
        self.store.register('A', 'sess_a')
        self.store.heartbeat('A', tool=True)
        first = self.store.agent('A')['last_tool']
        self.store.heartbeat('A')
        self.assertEqual(self.store.agent('A')['last_tool'], first)

    def test_heartbeat_survives_a_non_dict_agent_record(self):
        # agents/<名字>.json 是合法 JSON 但不是对象（手改成 [1]）：钩子每个事件都会走到 heartbeat，
        # 必须当"没有这条记录"处理，不能 TypeError 掀翻钩子（对面那支已有同款兜底，本机这条要对齐）
        self.store.register('A', 'sess_a')
        write_json(self.store.agents_dir / 'A.json', [1])
        self.store.heartbeat('A', tool=True)          # 不抛
        self.store.heartbeat('A')                     # 不抛
        self.assertEqual(read_json(self.store.agents_dir / 'A.json'), [1])   # 也没被改成别的形状

    def test_heartbeat_with_tool_on_remote_writes_hb_file(self):
        # 对面支：两个时刻都写进 hb/<名字>.json（agent 记录归中心管，对面不碰）
        write_json(self.store.root / 'machine.json', {'machine': 'OFFICE-PC'})
        self.store.heartbeat('bob', tool=True)
        rec = read_json(self.store.root / 'hb' / 'bob.json')
        self.assertIsInstance(rec['last_seen'], float)
        self.assertIsInstance(rec['last_tool'], float)

    def test_doorkeeper_registration(self):
        self.assertIsNone(self.store.doorkeeper_of('zcode'))
        self.store.update_harness_doorkeeper('zcode', last_patrol=5.0)  # 没有记录时静默
        self.store.set_harness_doorkeeper('zcode', 'sess_dk1')
        rec = self.store.doorkeeper_of('zcode')
        self.assertEqual((rec['session_id'], rec['wait_started'], rec['last_patrol']),
                         ('sess_dk1', None, None))
        self.store.update_harness_doorkeeper('zcode', wait_started=7.0, last_patrol=8.0)
        rec = self.store.doorkeeper_of('zcode')
        self.assertEqual((rec['session_id'], rec['wait_started'], rec['last_patrol']),
                         ('sess_dk1', 7.0, 8.0))        # 只改给定字段
        self.store.set_harness_doorkeeper('zcode', 'sess_dk2')   # 重建值守会话：后来者替换
        self.assertEqual(self.store.doorkeeper_of('zcode')['session_id'], 'sess_dk2')

    def test_set_doorkeeper_mutual_exclusion(self):
        # set_harness_doorkeeper 与 update_harness_doorkeeper 用同一把锁：登记不得落进
        # 一次读改写的中间，否则读改写会把刚写下的新登记覆盖回旧记录
        entered = threading.Event()
        a_exit = []

        def holder():
            with locked(self.store.wake_state_dir):
                entered.set()
                time.sleep(0.2)
                a_exit.append(time.time())

        t = threading.Thread(target=holder)
        t.start()
        self.assertTrue(entered.wait(5))  # 另一方已持锁，正停在读改写的中间
        self.store.set_harness_doorkeeper('zcode', 'sess_dk1')
        b_done = time.time()
        t.join(5)
        self.assertEqual(len(a_exit), 1)
        self.assertGreaterEqual(b_done, a_exit[0])  # 锁释放之后登记才完成
        self.assertEqual(self.store.doorkeeper_of('zcode')['session_id'], 'sess_dk1')

    def test_pending_wake_sorted_and_skips_unreadable(self):
        # 按文件名排序返回；内容不是 JSON 的文件跳过，不拖累其余请求
        for n in 'CAB':
            self.store.request_wake(n, 'sid-' + n)
        (self.store.wake_dir / 'bad.json').write_text('根本不是 JSON', encoding='utf-8')
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['A', 'B', 'C'])


class TestRequests(unittest.TestCase):
    """requests/ 请求目录：界面写 pending、巡检闸门认领进 claimed 的整条生命周期。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))

    # ---- 写入与两态读取 ----

    def test_write_request_lands_in_pending(self):
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'A'})
        self.assertEqual(rec['kind'], 'agent')            # 调用方给的字段原样保留
        self.assertTrue(valid_key(rec['id']))             # 编号要能再走一遍按编号的四个方法
        self.assertLessEqual(rec['ts'], time.time())      # 时间是 store 补的
        files = sorted(p.name for p in (self.store.requests_dir / 'pending').glob('*.json'))
        self.assertEqual(files, [rec['id'] + '.json'])
        self.assertEqual(self.store.pending_requests(), [rec])
        self.assertEqual(self.store.claimed_requests(), [])

    def test_request_reads_claimed_only(self):
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'A'})
        rid = rec['id']
        self.assertIsNone(self.store.request(rid))       # 还在 pending：没交到值守手里
        self.store.claim_requests('zcode')
        self.assertEqual(self.store.request(rid), rec)
        self.assertIsNone(self.store.request('99999999-deadbeef'))  # 没有这条请求

    # ---- 认领：只搬本部门的，别的部门的原地不动 ----

    def test_claim_requests_filters_by_harness(self):
        # Task 10 起建 harness 的请求不再是闸门的待办（谁都不认领，登记走 doorkeeper-join）：
        # 只有 agent／archive 且部门对得上的才搬走
        self.store.write_request({'kind': 'harness', 'harness': 'wb', 'token': 't1'})
        self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'A'})
        self.store.write_request({'kind': 'agent', 'harness': 'wb', 'name': 'B'})
        got = self.store.claim_requests('zcode')
        self.assertEqual([r['name'] for r in got], ['A'])            # harness 的原地不动
        left = self.store.pending_requests()
        self.assertEqual(sorted(r['kind'] for r in left), ['agent', 'harness'])
        self.assertEqual([r['name'] for r in left if 'name' in r], ['B'])
        self.assertEqual([r['kind'] for r in self.store.claimed_requests()], ['agent'])
        self.assertEqual([r['name'] for r in self.store.claim_requests('wb')], ['B'])  # 留给了 wb 的值守
        self.assertEqual([r['kind'] for r in self.store.pending_requests()], ['harness'])
        self.assertEqual(self.store.claim_requests('zcode'), [])     # 再跑一遍没有新的可搬
        # 另一台机器的部门是另一个部门：带 machine='OFFICE-PC' 的 agent 请求只被 'OFFICE-PC__zcode' 认领
        self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'machine': 'OFFICE-PC', 'name': 'R'})
        self.assertEqual(self.store.claim_requests('zcode'), [])     # 本机 zcode 认领不到它
        self.assertEqual([r['name'] for r in self.store.claim_requests('OFFICE-PC__zcode')], ['R'])

    def test_remote_doorkeeper_is_a_different_department(self):
        self.store.register('bob', 'sid-bob', 'OFFICE-PC', '', harness='zcode')
        self.store.set_harness_doorkeeper('OFFICE-PC__zcode', 'sess-dk-remote')
        self.assertIsNone(self.store.doorkeeper_of('zcode'))
        self.assertEqual(self.store.doorkeeper_by_session('sess-dk-remote'), 'OFFICE-PC__zcode')
        self.assertEqual([(r['harness'], r['machine']) for r in self.store.list_doorkeepers()],
                         [('zcode', 'OFFICE-PC')])
        self.store.request_wake('bob', 'sid-bob')
        self.assertEqual(self.store.claim_wake('zcode'), [])
        self.assertEqual([r['name'] for r in self.store.claim_wake('OFFICE-PC__zcode')], ['bob'])

    def test_write_request_stamps_machine_local_by_default(self):
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'zoe'})
        self.assertEqual(rec['machine'], 'local')
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'rex',
                                        'machine': 'OFFICE-PC'})
        self.assertEqual(rec['machine'], 'OFFICE-PC')

    def test_claim_requests_concurrent_no_double_claim(self):
        for i in range(10):
            self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'n%d' % i})
        results = []

        def worker():
            results.extend(self.store.claim_requests('zcode'))

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        ids = [r['id'] for r in results]
        self.assertEqual(len(ids), 10)
        self.assertEqual(len(set(ids)), 10)
        self.assertEqual(len(list((self.store.requests_dir / 'claimed').glob('*.json'))), 10)

    # ---- 消费、取消、重发 ----

    def test_consume_request_deletes_and_is_silent(self):
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode'})
        self.store.claim_requests('zcode')
        self.store.consume_request(rec['id'])
        self.assertIsNone(self.store.request(rec['id']))
        self.store.consume_request(rec['id'])            # 再删一次静默

    def test_cancel_request_both_states_and_missing(self):
        pending = self.store.write_request({'kind': 'agent', 'harness': 'zcode'})
        claimed = self.store.write_request({'kind': 'agent', 'harness': 'zcode'})
        self.store.claim_requests('zcode')
        self.assertTrue(self.store.cancel_request(claimed['id']))   # claimed 里删
        self.assertTrue(self.store.cancel_request(pending['id']))   # pending 里删
        self.assertFalse(self.store.cancel_request(pending['id']))  # 两处都没有：False

    def test_cancel_cannot_land_inside_an_update_request(self):
        # F4：取消的 unlink 若落在 update_request 的读与写之间，write_json 会在删除
        # 之后把文件重建——cancel 已返回 True、界面显示已取消，流程线程下一轮又读到
        # 请求。修法：cancel 的删除与 update 的读改写同持 requests 目录锁，删除只能
        # 排在整段读改写之前或之后。这里手工摆出那个时序：持锁（＝update 已读、还没
        # 写）让另一线程取消，再补上 update 的写——没有锁时取消插在中间、写把请求
        # 复活；有锁时取消只能排在写之后，文件最终不在
        rec = self.store.write_request({'kind': 'harness', 'machine': 'local',
                                        'harness': 'zcode', 'token': 't', 'step': 'key'})
        path = self.store.requests_dir / 'pending' / (rec['id'] + '.json')
        started, finished = threading.Event(), threading.Event()
        outcome = {}

        def cancel_thread():
            started.set()
            outcome['v'] = self.store.cancel_request(rec['id'])
            finished.set()

        t = threading.Thread(target=cancel_thread)
        with locked(self.store.requests_dir):            # update_request 的临界区（读已发生）
            t.start()                                    # 取消线程此刻才动手：必然排在锁后面
            self.assertTrue(started.wait(5))
            finished.wait(1.0)                           # 没有锁的旧世界：这里等到了删除
            write_json(path, dict(rec))                  # update 的写：旧世界把请求复活
        t.join(5)
        self.assertTrue(outcome.get('v'))
        self.assertFalse(path.exists())                  # 修复后：取消排在写之后，文件不在
        self.assertIsNone(self.store.request_any(rec['id']))

    def test_resend_request_back_to_pending(self):
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'A'})
        rid = rec['id']
        self.assertFalse(self.store.resend_request(rid))  # 还在 pending：不在 claimed
        self.store.claim_requests('zcode')
        self.assertTrue(self.store.resend_request(rid))   # 挑回 pending，内容不动
        self.assertEqual(self.store.pending_requests(), [rec])
        self.assertEqual(self.store.claimed_requests(), [])
        self.assertFalse(self.store.resend_request(rid))  # 已回 pending：不在 claimed

    def test_resend_request_queues_del_for_remote_machine(self):
        # 同步接线（Task 8）：对面部门的请求挑回 pending 时，中心 claimed 这份消失——
        # 对面上那份已认领的正本也要删，记进那台机器的待删名单；本机部门的请求不记
        remote_rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode',
                                               'name': 'r2', 'machine': 'OFFICE-PC'})
        self.store.claim_requests('OFFICE-PC__zcode')
        self.assertTrue(self.store.resend_request(remote_rec['id']))
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_del'],
                         ['requests/claimed/%s.json' % remote_rec['id']])
        local_rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'A2'})
        self.store.claim_requests('zcode')   # 只认领本机部门的：重发的 r2 是对面部门，原地不动
        self.assertTrue(self.store.resend_request(local_rec['id']))
        self.assertEqual(machines.sync_state(self.store, 'OFFICE-PC')['pending_del'],
                         ['requests/claimed/%s.json' % remote_rec['id']])

    # ---- 宽容读：坏文件不拖垮清单、不被认领 ----

    def test_requests_readers_skip_unreadable(self):
        # 手改坏、写一半的文件：读清单时跳过，认领时原地不动（闸门和快照另有各自的坏文件处理）
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode'})
        (self.store.requests_dir / 'pending' / 'bad.json').write_text('不是 JSON', encoding='utf-8')
        self.assertEqual(self.store.pending_requests(), [rec])
        self.assertEqual(self.store.claim_requests('zcode'), [rec])
        (self.store.requests_dir / 'claimed' / 'worse.json').write_text('也不是 JSON', encoding='utf-8')
        self.assertEqual(self.store.claimed_requests(), [rec])

    def test_claim_requests_skips_undecodable_file_in_place(self):
        # 解不成 UTF-8 的坏文件（排好文件之后）：认领循环逐文件原地跳过它，好请求照搬不丢——
        # 不能让一个手改坏的文件把整轮认领连锅端（好请求已搬进 claimed 却永不注入）
        rec = self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'A'})
        (self.store.requests_dir / 'pending' / 'zz-bad.json').write_bytes(b'\xff\xfe\xfa garbage')
        self.assertEqual(self.store.claim_requests('zcode'), [rec])
        self.assertEqual(self.store.claimed_requests(), [rec])
        self.assertTrue((self.store.requests_dir / 'pending' / 'zz-bad.json').exists())

    def test_claimable_requests_mirrors_claim_requests(self):
        # create-then-wait：「闸门现在会认领的请求」是只读判据，必须与 claim_requests 同一条——
        # 同一批 pending，两种读法结论相同；读不改名、不搬走
        def seed():
            for folder in ('pending', 'claimed'):      # 上一轮真认领搬进 claimed 的也要清
                for f in (self.store.requests_dir / folder).glob('*.json'):
                    f.unlink()
            self.store.write_request({'kind': 'harness', 'harness': 'wb', 'token': 't1'})
            self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'A'})
            self.store.write_request({'kind': 'agent', 'harness': 'wb', 'name': 'B'})
            self.store.write_request({'kind': 'weird', 'harness': 'zcode'})
            (self.store.requests_dir / 'pending' / 'bad.json').write_text('不是 JSON', encoding='utf-8')
            (self.store.requests_dir / 'pending' / 'zz-bad.json').write_bytes(b'\xff\xfe\xfa garbage')

        def label(rec):
            return rec['name'] if 'name' in rec else rec['kind']    # 没有名字的记录（认不出的 kind 等）：用 kind 当标签
        for dept, expected in (('zcode', ['A']), ('wb', ['B']), ('chatgpt', [])):
            # Task 10 起 harness 请求与认不出的 kind 都不算待办：只有 agent／archive 且部门对得上
            seed()
            self.assertEqual(sorted(map(label, self.store.claimable_requests(dept))), expected, dept)
            self.assertEqual(len(list((self.store.requests_dir / 'pending').glob('*.json'))), 6, dept)   # 只读：一个都没搬走
            self.assertEqual(self.store.claimed_requests(), [], dept)
            self.assertEqual(sorted(map(label, self.store.claim_requests(dept))), expected, dept)   # 与真认领结论相同
        self.store.claim_requests('zcode')
        self.store.claim_requests('wb')                         # 四条都搬走之后：空（坏文件不算）
        self.assertEqual(self.store.claimable_requests('zcode'), [])

    def test_preagent_sessions_finds_fresh_markers_by_request(self):
        d = self.store.root / 'preagents'
        d.mkdir(parents=True, exist_ok=True)
        write_json(d / 'sess-a.json', {'ts': now(), 'request': 'r1'})
        write_json(d / 'sess-b.json', {'ts': now(), 'request': 'r2'})       # 别的请求
        write_json(d / 'sess-c.json', {'ts': now()})                        # 没编号（值守版）
        write_json(d / 'sess-d.json', {'ts': now() - 700, 'request': 'r1'})  # 过期
        (d / 'sess-bad.json').write_text('不是 JSON', encoding='utf-8')      # 手改坏
        self.assertEqual(self.store.preagent_sessions('r1'), ['sess-a'])
        self.assertEqual(self.store.preagent_sessions('r2'), ['sess-b'])
        self.assertEqual(self.store.preagent_sessions('nope'), [])

    def test_preagent_sessions_is_sorted_and_deduped(self):
        d = self.store.root / 'preagents'
        d.mkdir(parents=True, exist_ok=True)
        write_json(d / 'sess-b.json', {'ts': now(), 'request': 'r1'})
        write_json(d / 'sess-a.json', {'ts': now(), 'request': 'r1'})
        write_json(d / 'sess-c.json', {'ts': now(), 'request': 'r1'})
        self.assertEqual(self.store.preagent_sessions('r1'), ['sess-a', 'sess-b', 'sess-c'])

    def test_drop_preagent_marker_is_silent_when_missing(self):
        d = self.store.root / 'preagents'
        d.mkdir(parents=True, exist_ok=True)
        write_json(d / 'sess-a.json', {'ts': now(), 'request': 'r1'})
        self.store.drop_preagent_marker('sess-a')
        self.assertFalse((d / 'sess-a.json').exists())
        self.store.drop_preagent_marker('sess-a')        # 再删一次不抛
        self.store.drop_preagent_marker('../../etc/passwd')   # 非法会话 ID：不拼路径、不抛


class TestDoorkeepers(unittest.TestCase):
    """doorkeepers/<harness>.json：每个部门一份值守登记；旧的单份 doorkeeper.json 构造时迁移。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.store = Store(self.root)

    # ---- 迁移：构造时搬一次，幂等，两边都在就不动 ----

    def test_migrates_legacy_doorkeeper_file(self):
        # 先在根下手写旧格式（一份在值的记录，带 last_patrol），构造后搬成 doorkeepers/zcode.json
        rec = {'session_id': 'sess-old', 'ts': 5.0, 'wait_started': 6.0, 'last_patrol': 7.0}
        write_json(self.root / 'doorkeeper.json', rec)
        Store(self.root)
        self.assertFalse((self.root / 'doorkeeper.json').exists())     # 旧文件没了
        self.assertEqual(read_json(self.root / 'doorkeepers' / 'zcode.json'), rec)  # 内容逐字段相等

    def test_migration_is_idempotent(self):
        # 旧文件搬走之后再构造：不抛，文件不再动（没有二次迁移可做）
        rec = {'session_id': 'sess-old', 'ts': 5.0, 'wait_started': None, 'last_patrol': 7.0}
        write_json(self.root / 'doorkeeper.json', rec)
        Store(self.root)
        Store(self.root)
        self.assertFalse((self.root / 'doorkeeper.json').exists())
        self.assertEqual(read_json(self.root / 'doorkeepers' / 'zcode.json'), rec)

    def test_migration_leaves_both_files_alone(self):
        # 两边都在：旧的留在原地，新记录一个字段不动（新的是后来登记的，不能被旧格式覆盖）
        write_json(self.root / 'doorkeeper.json',
                   {'session_id': 'sess-old', 'ts': 1.0, 'wait_started': None, 'last_patrol': None})
        write_json(self.root / 'doorkeepers' / 'zcode.json',
                   {'session_id': 'sess-new', 'ts': 2.0, 'wait_started': None, 'last_patrol': None})
        Store(self.root)
        self.assertEqual(read_json(self.root / 'doorkeeper.json')['session_id'], 'sess-old')
        self.assertEqual(read_json(self.root / 'doorkeepers' / 'zcode.json')['session_id'], 'sess-new')

    def test_migration_waits_for_wakestate_lock(self):
        # 迁移持 wakestate 目录锁（与登记的写同一把）：锁被占着时构造等锁，不得落进一次读改写的中间
        write_json(self.root / 'doorkeeper.json',
                   {'session_id': 'sess-old', 'ts': 5.0, 'wait_started': None, 'last_patrol': None})
        entered = threading.Event()
        a_exit = []

        def holder():
            with locked(self.store.wake_state_dir):
                entered.set()
                time.sleep(0.2)
                a_exit.append(time.time())

        t = threading.Thread(target=holder)
        t.start()
        self.assertTrue(entered.wait(5))  # 另一方已持锁
        Store(self.root)
        b_done = time.time()
        t.join(5)
        self.assertGreaterEqual(b_done, a_exit[0])  # 锁释放之后迁移才完成
        self.assertEqual(read_json(self.root / 'doorkeepers' / 'zcode.json')['session_id'], 'sess-old')

    # ---- 多部门：各存各的，互不影响 ----

    def test_harness_doorkeepers_are_independent(self):
        self.assertIsNone(self.store.doorkeeper_of('a'))      # 没有登记的部门返回 None
        self.store.set_harness_doorkeeper('a', 'sess-a')
        self.store.set_harness_doorkeeper('b', 'sess-b')
        self.assertEqual(self.store.doorkeeper_of('a')['session_id'], 'sess-a')
        self.assertEqual(self.store.doorkeeper_of('b')['session_id'], 'sess-b')
        for h in ('a', 'b'):
            # 新建记录的字段：挂等预算与巡检时间从 None 起算
            rec = self.store.doorkeeper_of(h)
            self.assertIsNone(rec['wait_started'])
            self.assertIsNone(rec['last_patrol'])
            self.assertIn('ts', rec)
        self.store.update_harness_doorkeeper('a', last_patrol=9.0)
        self.assertEqual(self.store.doorkeeper_of('a')['last_patrol'], 9.0)
        self.assertIsNone(self.store.doorkeeper_of('b')['last_patrol'])   # b 的记录不受影响
        self.store.set_harness_doorkeeper('a', 'sess-a2')                 # 重建值守会话：后来者替换
        self.assertEqual(self.store.doorkeeper_of('a')['session_id'], 'sess-a2')
        self.store.update_harness_doorkeeper('c', last_patrol=1.0)        # 没有登记的部门：空操作
        self.assertIsNone(self.store.doorkeeper_of('c'))

    def test_doorkeeper_by_session(self):
        self.assertIsNone(self.store.doorkeeper_by_session('nobody'))    # 一个登记都没有
        self.store.set_harness_doorkeeper('wb', 'sess-wb')
        self.store.set_harness_doorkeeper('zcode', 'sess-zc')
        self.assertEqual(self.store.doorkeeper_by_session('sess-wb'), 'wb')  # 正查
        self.assertEqual(self.store.doorkeeper_by_session('sess-zc'), 'zcode')
        self.assertIsNone(self.store.doorkeeper_by_session('sess-a'))        # 没登记过的会话
        # 同一会话登记了两个部门：按 harness 名排序取第一个，结果确定
        self.store.set_harness_doorkeeper('b', 'sess-wb')
        self.assertEqual(self.store.doorkeeper_by_session('sess-wb'), 'b')

    def test_list_doorkeepers_sorted_and_tolerant(self):
        self.assertEqual(self.store.list_doorkeepers(), [])
        self.store.set_harness_doorkeeper('wb', 'sess-wb')
        self.store.set_harness_doorkeeper('zcode', 'sess-zc')
        (self.store.doorkeepers_dir / 'bad.json').write_text('不是 JSON', encoding='utf-8')
        (self.store.doorkeepers_dir / 'worse.json').write_text('[1, 2]', encoding='utf-8')  # 读得出但不是对象
        recs = self.store.list_doorkeepers()
        self.assertEqual([r['harness'] for r in recs], ['wb', 'zcode'])  # 按文件名排序，坏文件跳过
        self.assertEqual(recs[0]['session_id'], 'sess-wb')               # 记录本身的原样带出
        self.assertEqual(recs[1]['session_id'], 'sess-zc')

    def test_list_doorkeepers_filename_wins_over_hand_edited_key(self):
        # 记录里手改塞了 harness 键也盖不过文件名（docstring：部门名从文件名来、不落盘）——
        # 反查 doorkeeper_by_session 的答案跟着文件名走
        write_json(self.store.doorkeepers_dir / 'wb.json',
                   {'session_id': 'sess-wb', 'harness': 'zcode'})
        recs = self.store.list_doorkeepers()
        self.assertEqual([r['harness'] for r in recs], ['wb'])
        self.assertEqual(self.store.doorkeeper_by_session('sess-wb'), 'wb')

    def test_default_harness_lives_in_store_and_ops_reexports(self):
        # 常量搬到 store（旧 doorkeeper.json 的迁移要用）；ops 经 import 转发，ops.DEFAULT_HARNESS 的老引用不动
        self.assertEqual(DEFAULT_HARNESS, 'zcode')
        self.assertEqual(ops.DEFAULT_HARNESS, 'zcode')
        self.assertIs(ops.DEFAULT_HARNESS, DEFAULT_HARNESS)


UUID1 = '9a441417-c3f7-4639-bf6a-bb65fbc4d3f2'
UUID2 = 'dcba5422-c725-477f-a536-d5c489df5b84'
U_ID = UUID1
U_SRC = '60ac9568-9a4f-478f-859e-70617e5eb9b0'


class TestProjects(unittest.TestCase):
    """项目注册表（projects.json）：add 进暂存、commit 原子换正本；过期与退避标记。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))

    def test_projects_add_and_commit_roundtrip(self):
        self.assertNotEqual(self.store.projects_add('link_anything=%s=local' % UUID1), '')
        self.assertNotEqual(self.store.projects_add('changan=%s=local' % UUID2), '')
        self.store.projects_commit()
        self.assertEqual(self.store.projects(), [
            {'title': 'link_anything', 'project_id': UUID1, 'source_server_id': 'local'},
            {'title': 'changan', 'project_id': UUID2, 'source_server_id': 'local'}])
        self.assertEqual(self.store.project_by_title('changan')['project_id'], UUID2)
        self.assertFalse(self.store.projects_stale())

    def test_projects_add_rsplit_keeps_equals_in_title(self):
        self.store.projects_add('a=b=%s=local' % UUID1)
        self.store.projects_commit()
        self.assertEqual(self.store.projects()[0]['title'], 'a=b')

    def test_projects_add_skips_remote(self):
        msg = self.store.projects_add('171开发机=%s=remote:server:x' % UUID1)
        self.assertIn('已跳过远端项目', msg)
        with self.assertRaises(ValueError):
            self.store.projects_commit()   # 暂存空：不换正本

    def test_source_server_ok_formats(self):
        from link.store import source_server_ok
        u = '60ac9568-9a4f-478f-859e-70617e5eb9b0'
        self.assertTrue(source_server_ok('local'))
        self.assertTrue(source_server_ok('remote:server:' + u))
        for bad in ('', 'local ', 'remote:server:', 'remote:server:XYZ', 'remote:server:' + u.upper(),
                    'remote:server:"' + u + '"', 'remote:server:' + u + '\n', None, 5):
            self.assertFalse(source_server_ok(bad), repr(bad))

    def test_projects_add_accepts_remote_source_on_source_machine(self):
        write_json(self.store.root / 'machine.json',
                   {'machine': '171docker', 'kind': 'source'})
        u = 'd1a181d7-91c0-48f1-8867-75be3aaf5d53'
        self.assertEqual(self.store.projects_add('drive2gauss=%s=remote:server:%s' % (u, U_SRC)),
                         '已暂存项目 drive2gauss')
        self.assertIn('已提交 1 个项目', self.store.projects_commit())
        [p] = self.store.projects()
        self.assertEqual(p['source_server_id'], 'remote:server:' + U_SRC)
        self.assertEqual(self.store.project_by_title('drive2gauss')['project_id'], u)

    def test_projects_add_still_skips_remote_without_source_kind(self):
        # 中心（没有 machine.json）或 kind 不是 source 的数据根：照旧跳过
        self.assertEqual(self.store.projects_add('x=%s=remote:server:%s' % (U_ID, U_SRC)),
                         '已跳过远端项目 x')
        write_json(self.store.root / 'machine.json', {'machine': '171docker'})
        self.assertEqual(self.store.projects_add('x=%s=remote:server:%s' % (U_ID, U_SRC)),
                         '已跳过远端项目 x')

    def test_project_by_title_and_commit_reject_bad_source_ids(self):
        bad = {'title': 'x', 'project_id': U_ID, 'source_server_id': 'remote:server:nope'}
        write_json(self.store.root / 'projects.json', {'projects': [bad]})
        self.assertIsNone(self.store.project_by_title('x'))
        write_json(self.store.projects_staging_path, {'projects': [bad]})
        with self.assertRaises(ValueError):
            self.store.projects_commit()

    def test_projects_add_rejects_bad_entries(self):
        for bad in ('', 'x', 'x=not-a-uuid=local', 'x' * 81 + '=%s=local' % UUID1,
                    'x\ny=%s=local' % UUID1):
            with self.assertRaises(ValueError):
                self.store.projects_add(bad)

    def test_projects_add_dedupe_last_wins(self):
        self.store.projects_add('a=%s=local' % UUID1)
        self.store.projects_add('a=%s=local' % UUID2)
        self.store.projects_commit()
        self.assertEqual(self.store.projects(),
                         [{'title': 'a', 'project_id': UUID2, 'source_server_id': 'local'}])

    def test_projects_commit_survives_unlink_permission_error(self):
        # 终审修复1：正本已原子换好之后删暂存撞上 PermissionError（AV/别的进程占着读）
        # 不算失败——提交照常成功；删不掉的暂存留给下一轮 add 重建。不拦的话值守会看见
        # 原生 traceback＋退出 1，重试又撞「暂存区为空」——一次成功的同步被演成失败。
        self.store.projects_add('a=%s=local' % UUID1)
        real_unlink = Path.unlink

        def _unlink(self, *a, **k):
            if self.name == 'projects.staging.json':
                raise PermissionError(13, '文件被占用')
            return real_unlink(self, *a, **k)

        with mock.patch.object(Path, 'unlink', _unlink):
            self.assertEqual(self.store.projects_commit(), '已提交 1 个项目')
        self.assertEqual([p['title'] for p in self.store.projects()], ['a'])

    def test_project_by_title_validates_entry_shape(self):
        # 终审修复2：读侧校验——手改正本造出的「标题对得上但条目不成形」（缺 project_id、
        # projectId 非 UUID、非本机）不命中，按「查不到→跳过」返回 None：缺键的条目会把
        # render_jobs 打成 KeyError（整轮巡检 fail-closed），未校验的值也不该进注入（§5.9）。
        write_json(self.store.projects_path, {'projects': [
            {'title': '缺', 'source_server_id': 'local'},
            {'title': '坏', 'project_id': 'not-a-uuid', 'source_server_id': 'local'},
            {'title': '远', 'project_id': UUID1, 'source_server_id': 'remote:server:x'},
            {'title': '好', 'project_id': UUID2, 'source_server_id': 'local'}]})
        self.assertIsNone(self.store.project_by_title('缺'))
        self.assertIsNone(self.store.project_by_title('坏'))
        self.assertIsNone(self.store.project_by_title('远'))
        self.assertEqual(self.store.project_by_title('好')['project_id'], UUID2)

    def test_projects_add_drops_non_dict_staging_entries(self):
        # 终审修复3：手改坏的暂存（合法 JSON 列表里混进非对象）在 add 的去重里过滤掉
        # ——不然它每轮 add 都幸存、每次 commit 都 ValueError，卡死到操作者删文件为止。
        write_json(self.store.projects_staging_path, {'projects': ['毒', 42]})
        self.assertNotEqual(self.store.projects_add('a=%s=local' % UUID1), '')
        self.assertIn('1 个项目', self.store.projects_commit())
        self.assertEqual(self.store.projects(),
                         [{'title': 'a', 'project_id': UUID1, 'source_server_id': 'local'}])

    def test_projects_staging_stale_resets(self):
        self.store.projects_add('a=%s=local' % UUID1)
        st = self.store.root / 'projects.staging.json'
        old = time.time() - 700
        os.utime(st, (old, old))          # 暂存拨回 700 秒前：上轮残留
        self.store.projects_add('b=%s=local' % UUID2)
        self.store.projects_commit()
        self.assertEqual([p['title'] for p in self.store.projects()], ['b'])

    def test_projects_commit_rejects_hand_poisoned_staging(self):
        # 终审补测①：手改坏的暂存条目（标题合法但 projectId 非 UUID）在 commit 换正本前
        # 被拦——ValueError、正本不换（把 commit 侧校验这条路钉进测试）。
        write_json(self.store.projects_staging_path, {'projects': [
            {'title': 't', 'project_id': 'not-a-uuid', 'source_server_id': 'local'}]})
        with self.assertRaises(ValueError):
            self.store.projects_commit()
        self.assertEqual(self.store.projects(), [])

    def test_projects_commit_empty_rejects(self):
        with self.assertRaises(ValueError):
            self.store.projects_commit()
        self.assertEqual(self.store.projects(), [])

    def test_projects_tolerant_read(self):
        (self.store.root / 'projects.json').write_text('{bad', encoding='utf-8')
        self.assertEqual(self.store.projects(), [])
        self.assertTrue(self.store.projects_stale())
        self.assertIsNone(self.store.project_by_title('x'))

    def test_should_sync_projects_backoff(self):
        self.assertTrue(self.store.should_sync_projects())    # 无正本、无标记：要同步，并写下标记
        self.assertFalse(self.store.should_sync_projects())   # 退避窗内：不再注入（值守失败也不空烧）
        old = time.time() - 700
        os.utime(self.store.root / 'projects.attempt.json', (old, old))
        self.assertTrue(self.store.should_sync_projects())    # 过了退避窗：再试

    def test_should_sync_false_when_fresh(self):
        self.store.projects_add('a=%s=local' % UUID1)
        self.store.projects_commit()
        self.assertFalse(self.store.should_sync_projects())   # 正本新鲜：不同步


if __name__ == '__main__':
    unittest.main()
