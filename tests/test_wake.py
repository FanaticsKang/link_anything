"""wake.py 测试：巡检三个条件、去重、冷却、重试上限与降频、认领、挂等与每轮预算、闸门。"""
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

    # ---- I1：一个坏记录不能拖垮整轮巡检 ----

    def test_corrupt_agent_file_is_skipped(self):
        self.store.register('C', 'sid-C', 'local', '')
        (self.store.agents_dir / 'B.json').write_text('根本不是 JSON', encoding='utf-8')
        for n in ('A', 'C'):
            mail(self.store, n)
            make_idle(self.store, n, 1000.0)
        bad = []
        self.assertEqual(wake.sweep(self.store, ts=1000.0, on_bad=bad.append), 2)
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['A', 'C'])
        self.assertEqual(bad, ['B.json'])
        wake.stuck(self.store)                     # status 的两个查询也不因坏文件抛错
        wake.last_claim(self.store)

    def test_unprocessable_agent_record_is_skipped(self):
        # 读得出但处理不了的记录同样只跳过它，并报出文件名；没有 name 的靠文件名也报得出来
        self.store.register('C', 'sid-C', 'local', '')
        write_json(self.store.agents_dir / 'B.json', {'name': 'B', 'session_id': 'sid-B'})   # 缺 last_seen
        (self.store.agents_dir / 'D.json').write_text('["不是字典"]', encoding='utf-8')
        (self.store.agents_dir / 'E.json').write_text('{"session_id": "sid-E"}', encoding='utf-8')   # 没有 name
        for n in ('A', 'C'):
            mail(self.store, n)
            make_idle(self.store, n, 1000.0)
        bad = []
        self.assertEqual(wake.sweep(self.store, ts=1000.0, on_bad=bad.append), 2)
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['A', 'C'])
        self.assertEqual(sorted(bad), ['B.json', 'D.json', 'E.json'])
        self.assertEqual(wake.stuck(self.store), [])
        self.assertIsNone(wake.last_claim(self.store))

    def test_corrupt_wake_state_only_skips_that_agent(self):
        # 重试状态文件读不出：这一个 agent 这一轮不再被叫，排在它后面的照常
        self.store.register('C', 'sid-C', 'local', '')
        (self.store.wake_state_dir / 'B.json').write_text('重试状态坏了', encoding='utf-8')
        for n in ('A', 'B', 'C'):
            mail(self.store, n)
            make_idle(self.store, n, 1000.0)
        bad = []
        self.assertEqual(wake.sweep(self.store, ts=1000.0, on_bad=bad.append), 2)
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['A', 'C'])
        self.assertEqual(bad, ['B.json'])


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

    def test_wait_treats_nan_as_default(self):
        # NaN 的任何比较都是假：不规范化的话超时判断永不成立，挂等停不下来。
        # 保险：假时钟一旦走过头就直接判失败，不让用例真的挂死
        for bad in (float('nan'), float('inf')):
            box, clock, sleep = self._clock()

            def guarded_sleep(s):
                sleep(s)
                if box[0] > wake.WAIT_MAX + 1:
                    raise AssertionError('挂等没有超时')
            self.assertEqual(
                wake.wait(self.store, timeout=bad, sleep=guarded_sleep, clock=clock), [],
                'timeout=%r' % bad)
            self.assertTrue(wake.WAIT_MAX <= box[0] <= wake.WAIT_MAX + wake.WAIT_POLL, 'timeout=%r' % bad)
        box, clock, sleep = self._clock()                     # -inf 是负数：按 0 处理，立刻返回
        self.assertEqual(wake.wait(self.store, timeout=float('-inf'), sleep=sleep, clock=clock), [])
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

    def test_wait_stops_when_doorkeeper_is_replaced(self):
        # M6：挂等期间换了值守会话——旧值守这一次不再认领，也不给新登记盖巡检章
        self.store.set_doorkeeper('sess_dk')
        box, clock, sleep = self._clock()

        def swap_then_request(s):
            sleep(s)
            self.store.set_doorkeeper('sess_new')        # 操作者换了人
            self.store.request_wake('A', 'sid-A')        # 同时来了一条请求
        self.assertEqual(wake.wait(self.store, sleep=swap_then_request, clock=clock, sid='sess_dk'), [])
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['A'])   # 请求原地不动
        self.assertIsNone(self.store.doorkeeper()['last_patrol'])   # 没给新登记盖巡检章


class TestGate(_WakeTest):

    PY, CLI = 'C:/py.exe', 'C:/cli.py'

    def setUp(self):
        super().setUp()
        self.store.set_doorkeeper('sess_dk')

    def gate(self, prompt, sid='sess_dk'):
        return wake.gate(self.store, sid, prompt, self.PY, self.CLI)

    def request_for_a(self):
        mail(self.store, 'A')
        make_idle(self.store, 'A', 1000.0)
        self.assertEqual(wake.sweep(self.store, ts=1000.0), 1)

    def test_non_patrol_prompts_untouched(self):
        self.request_for_a()
        self.assertIsNone(self.gate('你好'))
        self.assertIsNone(self.gate(None))
        quoting = '请创建定时任务，prompt 是 ' + wake.PATROL_PROMPT    # 引用了巡检文本，但不是以标记开头
        self.assertIsNone(self.gate(quoting))
        self.assertEqual(len(self.store.pending_wake()), 1)           # 请求没被碰

    def test_no_request_blocks_and_stamps_patrol(self):
        verdict = self.gate(wake.PATROL_PROMPT)
        self.assertIsInstance(verdict, wake.Blocked)
        self.assertIsNone(self.store.doorkeeper()['wait_started'])    # 没放行：不起算预算
        self.assertIsNotNone(self.store.doorkeeper()['last_patrol'])  # 但记下了"值守还在"

    def test_request_is_claimed_and_rendered_without_content(self):
        self.request_for_a()
        text = self.gate(wake.PATROL_PROMPT)
        self.assertIn('有 1 个 agent 待唤醒', text)
        self.assertIn('A（会话 ID：sid-A）', text)
        self.assertIn(wake.TRIGGER, text)
        self.assertIn('%s "%s" wake-wait --timeout 540' % (self.PY, self.CLI), text)
        self.assertNotIn('秘密内容', text)
        self.assertEqual(self.store.pending_wake(), [])
        self.assertIsNotNone(self.store.doorkeeper()['wait_started'])  # 放行即起算本轮预算
        # R9：值守会话必须读投递的返回值，被拒时加载后重发——整段锚定，防止措辞被改弱
        self.assertIn('请先对上面每个会话各调用一次 SendToSession', text)
        self.assertIn(
            '然后，逐个检查 SendToSession 的返回值：只有 admission 是 accepted 才算送达。\n'
            '如果某个会话的 admission 是 rejected（原因多为 sessionNotFound：该会话空闲太久，已被应用卸载），'
            '就对该会话调用一次 OpenSession。\n'
            '必须等 OpenSession 的结果返回后，再单独对该会话重发一次同样的 SendToSession，不要把这两步放在同一批调用里。\n'
            '重发仍被拒就跳过它，继续处理下一个。其它返回值也算未送达：不要重试，直接处理下一个。', text)

    def test_unregistered_session_patrol_is_blocked(self):
        self.request_for_a()
        verdict = wake.gate(self.store, 'sess_other', wake.PATROL_PROMPT, self.PY, self.CLI)
        self.assertIsInstance(verdict, wake.Blocked)
        self.assertIn('不是登记的值守会话', verdict.reason)
        self.assertEqual(len(self.store.pending_wake()), 1)           # 请求原地不动

    def test_patrol_stale(self):
        self.store.update_doorkeeper(ts=1000.0)                      # 登记后从没巡检过
        self.assertFalse(wake.patrol_stale(self.store, ts=1000.0 + wake.PATROL_STALE_SECONDS))
        self.assertTrue(wake.patrol_stale(self.store, ts=1000.0 + wake.PATROL_STALE_SECONDS + 1))
        self.store.update_doorkeeper(last_patrol=2000.0)              # 巡检过：从那次算起
        self.assertFalse(wake.patrol_stale(self.store, ts=2000.0 + wake.PATROL_STALE_SECONDS))
        self.assertTrue(wake.patrol_stale(self.store, ts=2000.0 + wake.PATROL_STALE_SECONDS + 1))

    def test_is_trigger_tolerates_trailing_rewording(self):
        # M3：值守模型在固定触发语后面润色一两句仍然算数；标记不在开头的不算
        self.assertTrue(wake.is_trigger(wake.TRIGGER))
        self.assertTrue(wake.is_trigger(wake.TRIGGER + '，谢谢。'))
        self.assertFalse(wake.is_trigger('请处理：' + wake.TRIGGER))     # 标记不在开头
        self.assertFalse(wake.is_trigger(None))

    def test_opening_prompt_is_not_a_patrol(self):
        text = wake.opening_prompt(self.PY, self.CLI)
        self.assertIsNone(self.gate(text))                           # 开场白不被拦
        for needle in ('CronCreate', 'cron="* * * * *"', 'recurring=true',
                       'whoami', wake.PATROL_PROMPT):
            self.assertIn(needle, text)
        howto = wake.doorkeeper_howto(self.PY, self.CLI)
        for needle in ('hooks on', 'doorkeeper --session', '删除旧会话的定时任务'):
            self.assertIn(needle, howto)


if __name__ == '__main__':
    unittest.main()
