"""store.py 数据层测试：注册表、有向边、三路队列、唤醒请求队列、收件箱、spool、心跳。"""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from link.ported import locked, write_json
from link.store import MAX_BODY, STOP_FILE, Store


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

    # ---- 投递与收取 ----

    def test_deliver_idempotent(self):
        self.store.register('B', 'sid-B', 'local', '')
        msg = {'id': 'm1', 'from': 'A', 'body': 'x', 'ts': 1}
        self.store.deliver('B', msg)
        self.store.deliver('B', msg)
        self.assertEqual(len(list((self.store.inbox_dir('B')).glob('*.json'))), 1)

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

    def test_doorkeeper_registration(self):
        self.assertIsNone(self.store.doorkeeper())
        self.store.update_doorkeeper(last_patrol=5.0)  # 没有记录时静默
        self.store.set_doorkeeper('sess_dk1')
        rec = self.store.doorkeeper()
        self.assertEqual((rec['session_id'], rec['wait_started'], rec['last_patrol']),
                         ('sess_dk1', None, None))
        self.store.update_doorkeeper(wait_started=7.0, last_patrol=8.0)
        rec = self.store.doorkeeper()
        self.assertEqual((rec['session_id'], rec['wait_started'], rec['last_patrol']),
                         ('sess_dk1', 7.0, 8.0))        # 只改给定字段
        self.store.set_doorkeeper('sess_dk2')          # 重建值守会话：后来者替换
        self.assertEqual(self.store.doorkeeper()['session_id'], 'sess_dk2')

    def test_set_doorkeeper_mutual_exclusion(self):
        # set_doorkeeper 与 update_doorkeeper 用同一把锁：登记不得落进一次读改写的中间，
        # 否则读改写会把刚写下的新登记覆盖回旧记录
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
        self.store.set_doorkeeper('sess_dk1')
        b_done = time.time()
        t.join(5)
        self.assertEqual(len(a_exit), 1)
        self.assertGreaterEqual(b_done, a_exit[0])  # 锁释放之后登记才完成
        self.assertEqual(self.store.doorkeeper()['session_id'], 'sess_dk1')

    def test_pending_wake_sorted_and_skips_unreadable(self):
        # 按文件名排序返回；内容不是 JSON 的文件跳过，不拖累其余请求
        for n in 'CAB':
            self.store.request_wake(n, 'sid-' + n)
        (self.store.wake_dir / 'bad.json').write_text('根本不是 JSON', encoding='utf-8')
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['A', 'B', 'C'])


if __name__ == '__main__':
    unittest.main()
