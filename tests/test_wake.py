"""wake.py 测试：巡检三个条件、去重、冷却、重试上限与降频、认领、挂等与每轮预算。"""
import tempfile
import unittest
from pathlib import Path

from link import wake
from link.ported import write_json
from link.store import Store


def make_idle(store, name, ts):
    """把 agent 的 last_seen 拨到 ts 之前 61 秒，模拟空闲。"""
    rec = store.agent(name)
    rec['last_seen'] = ts - wake.IDLE_SECONDS - 1
    write_json(store.agents_dir / (name + '.json'), rec)


def mail(store, name, body='秘密内容'):
    store.deliver(name, {'id': 'm-%s-%s' % (name, body), 'from': 'X', 'body': body, 'ts': 1})


class _WakeTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))
        self.store.register('A', 'sid-A', 'local', '')
        self.store.register('B', 'sid-B', 'local', '')


class TestSweep(_WakeTest):

    def test_mail_and_idle_writes_request(self):
        mail(self.store, 'A')
        make_idle(self.store, 'A', 1000.0)        # B 刚注册，是活跃的
        self.assertEqual(wake.sweep(self.store, ts=1000.0), 1)
        self.assertEqual([(r['name'], r['session_id']) for r in self.store.pending_wake()],
                         [('A', 'sid-A')])

    def test_no_mail_or_active_writes_nothing(self):
        make_idle(self.store, 'A', 1000.0)        # 空闲但没信
        mail(self.store, 'B')                     # 有信但活跃
        self.assertEqual(wake.sweep(self.store, ts=1000.0), 0)
        self.assertEqual(self.store.pending_wake(), [])

    def test_pending_request_not_duplicated(self):
        mail(self.store, 'A')
        make_idle(self.store, 'A', 1000.0)
        self.assertEqual(wake.sweep(self.store, ts=1000.0), 1)
        self.assertEqual(wake.sweep(self.store, ts=1006.0), 0)
        self.assertEqual(len(self.store.pending_wake()), 1)

    def test_cooldown_then_retry(self):
        mail(self.store, 'A')
        make_idle(self.store, 'A', 1000.0)
        self.assertEqual(wake.sweep(self.store, ts=1000.0), 1)
        self.assertEqual(wake.claim(self.store, ts=1001.0),
                         [{'name': 'A', 'session_id': 'sid-A'}])
        self.assertEqual(wake.sweep(self.store, ts=1001.0 + wake.COOLDOWN_SECONDS - 1), 0)
        self.assertEqual(wake.sweep(self.store, ts=1001.0 + wake.COOLDOWN_SECONDS + 1), 1)

    def test_retry_cap_slows_retries_and_activity_resets(self):
        mail(self.store, 'A')
        make_idle(self.store, 'A', 1000.0)
        ts = 1000.0
        for _ in range(wake.MAX_ATTEMPTS):
            self.assertEqual(wake.sweep(self.store, ts=ts), 1)
            last_claim_ts = ts + 1
            wake.claim(self.store, ts=last_claim_ts)
            ts += wake.COOLDOWN_SECONDS + 2
        self.assertEqual(wake.sweep(self.store, ts=ts), 0)        # 满 3 次：不再每 90 秒叫
        self.assertEqual(wake.stuck(self.store), ['A'])
        self.assertEqual(wake.last_claim(self.store), last_claim_ts)
        self.assertEqual(wake.sweep(self.store, ts=last_claim_ts + wake.STUCK_RETRY_SECONDS - 1), 0)
        self.assertEqual(wake.sweep(self.store, ts=last_claim_ts + wake.STUCK_RETRY_SECONDS + 1), 1)
        wake.claim(self.store)                       # 取走这次降频重试的请求
        rec = self.store.agent('A')                              # 它有了新的活动
        rec['last_seen'] = 5000.0
        write_json(self.store.agents_dir / 'A.json', rec)
        self.assertEqual(wake.sweep(self.store, ts=5000.0), 0)
        self.assertEqual(wake.stuck(self.store), [])
        make_idle(self.store, 'A', 6000.0)
        self.assertEqual(wake.sweep(self.store, ts=6000.0), 1)   # 重新计数

    def test_claim_counts_and_drains(self):
        for n in ('B', 'A'):
            self.store.request_wake(n, 'sid-' + n)
        self.assertEqual(wake.claim(self.store, ts=1000.0),
                         [{'name': 'A', 'session_id': 'sid-A'},
                          {'name': 'B', 'session_id': 'sid-B'}])
        self.assertEqual(self.store.wake_state('A'), {'claims': 1, 'claimed_at': 1000.0})
        self.assertEqual(wake.claim(self.store, ts=1000.0), [])


class TestWait(_WakeTest):

    def _clock(self):
        box = [0.0]
        return box, (lambda: box[0]), (lambda s: box.__setitem__(0, box[0] + s))

    def test_pending_request_returns_without_sleeping(self):
        self.store.request_wake('A', 'sid-A')
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, sleep=sleep, clock=clock),
                         [{'name': 'A', 'session_id': 'sid-A'}])
        self.assertEqual(box[0], 0.0)

    def test_polls_until_request_appears(self):
        box, clock, sleep = self._clock()

        def sleep_then_request(s):
            sleep(s)
            if box[0] >= 2 * wake.WAIT_POLL:
                self.store.request_wake('B', 'sid-B')
        self.assertEqual(wake.wait(self.store, sleep=sleep_then_request, clock=clock),
                         [{'name': 'B', 'session_id': 'sid-B'}])
        self.assertAlmostEqual(box[0], 2 * wake.WAIT_POLL)

    def test_timeout_returns_empty(self):
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, timeout=2.0, sleep=sleep, clock=clock), [])
        self.assertTrue(2.0 <= box[0] <= 2.0 + wake.WAIT_POLL)

    def test_wait_clamps_timeout(self):
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, timeout=99999, sleep=sleep, clock=clock), [])
        self.assertTrue(wake.WAIT_MAX <= box[0] <= wake.WAIT_MAX + wake.WAIT_POLL)
        box[0] = 0.0
        self.assertEqual(wake.wait(self.store, timeout=-5, sleep=sleep, clock=clock), [])
        self.assertEqual(box[0], 0.0)

    def test_turn_budget_limits_total_waiting(self):
        self.store.set_doorkeeper('sess_dk')
        self.store.update_doorkeeper(wait_started=100.0)
        box, clock, sleep = self._clock()
        box[0] = 100.0 + 400.0                    # 本轮预算已用 400 秒，只剩 140 秒
        self.assertEqual(wake.wait(self.store, sleep=sleep, clock=clock), [])
        self.assertTrue(640.0 <= box[0] <= 640.0 + wake.WAIT_POLL)
        box[0] = 100.0 + 541.0                    # 预算已用完：立刻返回
        self.assertEqual(wake.wait(self.store, sleep=sleep, clock=clock), [])
        self.assertEqual(box[0], 641.0)

    def test_wait_stamps_patrol(self):
        self.store.set_doorkeeper('sess_dk')
        self.assertIsNone(self.store.doorkeeper()['last_patrol'])
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, timeout=0, sleep=sleep, clock=clock), [])
        self.assertEqual(self.store.doorkeeper()['last_patrol'], box[0])


if __name__ == '__main__':
    unittest.main()
