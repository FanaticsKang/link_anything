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

    def register_wb(self, name, sid):
        """注册一个 wb 部门的 agent：认领按部门过滤的测试用它当对照项。"""
        self.store.register(name, sid, 'local', '', harness='wb')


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

    # ---- ui3：认领按部门 ----

    def test_claim_wake_filters_by_harness(self):
        # A（zcode）与 W（wb）都有信且空闲：wb 的值守只搬 W 的请求，A 的原地不动
        self.register_wb('W', 'sid-W')
        for n in ('A', 'W'):
            mail(self.store, n)
            make_idle(self.store, n, 1000.0)
        self.assertEqual(wake.sweep(self.store, ts=1000.0), 2)          # 两个部门都有请求
        self.assertEqual(wake.claim(self.store, ts=1001.0, harness='wb'),
                         [{'name': 'W', 'session_id': 'sid-W'}])        # 名单只含 W
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['A'])
        # store 级同一条规则：剩下的是别部门的请求与孤儿（agent 已删），wb 再认领还是空
        self.store.request_wake('Gone', 'sid-Gone')
        self.assertEqual([(r['name'], r['session_id']) for r in self.store.claim_wake('wb')], [])
        self.assertEqual(sorted(r['name'] for r in self.store.pending_wake()), ['A', 'Gone'])
        # zcode 的值守认领走自己部门的；孤儿留给不传 harness 的整箱认领（gate 迁移前的过渡兜底）
        self.assertEqual(wake.claim(self.store, ts=1002.0, harness='zcode'),
                         [{'name': 'A', 'session_id': 'sid-A'}])
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['Gone'])
        self.assertEqual(wake.claim(self.store, ts=1003.0),
                         [{'name': 'Gone', 'session_id': 'sid-Gone'}])
        self.assertEqual(self.store.pending_wake(), [])

    def test_claim_wake_leaves_unreadable_agent_record(self):
        # agent 记录读不出认不出部门：请求原地不动，一个坏文件也不拖垮这一轮认领
        self.store.request_wake('A', 'sid-A')
        self.store.request_wake('B', 'sid-B')
        (self.store.agents_dir / 'B.json').write_text('根本不是 JSON', encoding='utf-8')
        self.assertEqual([(r['name'], r['session_id']) for r in self.store.claim_wake('zcode')],
                         [('A', 'sid-A')])
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['B'])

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

    def test_wait_claims_only_own_harness(self):
        # ui3：挂等只认领本部门的请求；巡检章也只盖在本部门的登记上，别的部门不受牵连
        self.register_wb('W', 'sid-W')
        self.store.set_harness_doorkeeper('wb', 'sess_wb')
        self.store.request_wake('A', 'sid-A')
        self.store.request_wake('W', 'sid-W')
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, sleep=sleep, clock=clock, sid='sess_wb'),
                         [{'name': 'W', 'session_id': 'sid-W'}])
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['A'])   # A 的留给 zcode 值守
        self.assertEqual(self.store.doorkeeper_of('wb')['last_patrol'], box[0])   # 章盖在 wb 名下

    def test_wait_ignores_other_harness_pending_requests(self):
        # 评审修复（Important）：pending_wake() 看的是整个队列——挂着的只有别部门的请求时，
        # 认领回空不算「有请求」，要继续等本部门的；空名单只属于超时/预算用完/换人三种情形，
        # 否则反复调用 wait 的循环（wake-wait 的用法）会不睡地空转
        self.register_wb('W', 'sid-W')
        self.store.set_harness_doorkeeper('wb', 'sess_wb')
        self.store.request_wake('A', 'sid-A')            # 只有 zcode 的请求挂着
        box, clock, sleep = self._clock()

        def sleep_then_own_request(s):
            sleep(s)
            if box[0] >= 2 * wake.WAIT_POLL:
                self.store.request_wake('W', 'sid-W')    # 第 3 次轮询时本部门的请求才来
        self.assertEqual(wake.wait(self.store, timeout=5.0, sleep=sleep_then_own_request,
                                   clock=clock, sid='sess_wb'),
                         [{'name': 'W', 'session_id': 'sid-W'}])   # 继续等到了本部门的
        self.assertAlmostEqual(box[0], 2 * wake.WAIT_POLL)
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['A'])   # A 原地不动
        box, clock, sleep = self._clock()                # 本部门的请求一直不来：到点超时
        self.assertEqual(wake.wait(self.store, timeout=1.0, sleep=sleep, clock=clock, sid='sess_wb'), [])
        self.assertTrue(1.0 <= box[0] <= 1.0 + wake.WAIT_POLL)     # 等满窗口，没有空手短路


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

    def test_is_doorkeeper_reverse_lookup(self):
        # ui3：值守身份按部门反查——登记在任何一个部门名下都算值守，哪个都不是就不算
        self.assertFalse(wake.is_doorkeeper(self.store, 'sess_wb'))
        self.store.set_harness_doorkeeper('wb', 'sess_wb')
        self.assertTrue(wake.is_doorkeeper(self.store, 'sess_wb'))
        self.assertFalse(wake.is_doorkeeper(self.store, 'sess_other'))

    def test_patrol_stale(self):
        self.store.update_doorkeeper(ts=1000.0)                      # 登记后从没巡检过
        self.assertFalse(wake.patrol_stale(self.store, 'zcode', ts=1000.0 + wake.PATROL_STALE_SECONDS))
        self.assertTrue(wake.patrol_stale(self.store, 'zcode', ts=1000.0 + wake.PATROL_STALE_SECONDS + 1))
        self.store.update_doorkeeper(last_patrol=2000.0)              # 巡检过：从那次算起
        self.assertFalse(wake.patrol_stale(self.store, 'zcode', ts=2000.0 + wake.PATROL_STALE_SECONDS))
        self.assertTrue(wake.patrol_stale(self.store, 'zcode', ts=2000.0 + wake.PATROL_STALE_SECONDS + 1))

    def test_patrol_stale_per_harness(self):
        # ui3：失联按部门算——wb 的记录再新也救不了 zcode 的失联；没登记的部门不算失联
        ts = 2000.0 + wake.PATROL_STALE_SECONDS + 1
        self.store.set_harness_doorkeeper('zcode', 'sess_z')
        self.store.set_harness_doorkeeper('wb', 'sess_w')
        self.store.update_harness_doorkeeper('zcode', ts=1000.0)              # 登记后从没巡检过
        self.store.update_harness_doorkeeper('wb', last_patrol=ts - 60.0)    # 一分钟前刚巡检过
        self.assertTrue(wake.patrol_stale(self.store, 'zcode', ts=ts))       # 从登记时间算起，已失联
        self.assertFalse(wake.patrol_stale(self.store, 'wb', ts=ts))
        self.assertFalse(wake.patrol_stale(self.store, 'chatgpt', ts=ts))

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
