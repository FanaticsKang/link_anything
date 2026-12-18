"""wake.py 测试：巡检三个条件、去重、冷却、重试上限与降频、认领、挂等与每轮预算、
闸门（含 ui3 的待办段认领注入、ui4 的项目清单同步块注入）与注入模板的逐字断言。"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from link import breaker, wake
from link.ported import write_json
from link.store import Store

# ui4：项目注册表用例的 projectId（与 test_store/test_cli 里的 UUID1 同值）
UUID1 = '9a441417-c3f7-4639-bf6a-bb65fbc4d3f2'
# ui4：render_jobs 按项目渲染用例的第二个 projectId（与 test_store 里的 UUID2 同值）
UUID2 = 'dcba5422-c725-477f-a536-d5c489df5b84'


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
        self.assertEqual(wake.claim(self.store, ts=1001.0, dept='wb'),
                         [{'name': 'W', 'session_id': 'sid-W'}])        # 名单只含 W
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['A'])
        # store 级同一条规则：剩下的是别部门的请求与孤儿（agent 已删），wb 再认领还是空
        self.store.request_wake('Gone', 'sid-Gone')
        self.assertEqual([(r['name'], r['session_id']) for r in self.store.claim_wake('wb')], [])
        self.assertEqual(sorted(r['name'] for r in self.store.pending_wake()), ['A', 'Gone'])
        # zcode 的值守认领走自己部门的；孤儿留给不传 dept 的整箱认领（gate 迁移前的过渡兜底）
        self.assertEqual(wake.claim(self.store, ts=1002.0, dept='zcode'),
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
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.update_harness_doorkeeper('zcode', wait_started=100.0)
        box, clock, sleep = self._clock()
        box[0] = 100.0 + 400.0                    # 本轮预算已用 400 秒，只剩 140 秒
        self.assertEqual(wake.wait(self.store, sleep=sleep, clock=clock), [])
        self.assertTrue(640.0 <= box[0] <= 640.0 + wake.WAIT_POLL)
        box[0] = 100.0 + 541.0                    # 预算已用完：立刻返回
        self.assertEqual(wake.wait(self.store, sleep=sleep, clock=clock), [])
        self.assertEqual(box[0], 641.0)

    def test_wait_stamps_patrol(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.assertIsNone(self.store.doorkeeper_of('zcode')['last_patrol'])
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, timeout=0, sleep=sleep, clock=clock), [])
        self.assertEqual(self.store.doorkeeper_of('zcode')['last_patrol'], box[0])

    def test_wait_stops_when_doorkeeper_is_replaced(self):
        # M6：挂等期间换了值守会话——旧值守这一次不再认领，也不给新登记盖巡检章
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        box, clock, sleep = self._clock()

        def swap_then_request(s):
            sleep(s)
            self.store.set_harness_doorkeeper('zcode', 'sess_new')        # 操作者换了人
            self.store.request_wake('A', 'sid-A')        # 同时来了一条请求
        self.assertEqual(wake.wait(self.store, sleep=swap_then_request, clock=clock, sid='sess_dk'), [])
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['A'])   # 请求原地不动
        self.assertIsNone(self.store.doorkeeper_of('zcode')['last_patrol'])   # 没给新登记盖巡检章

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

    def test_wait_ends_when_own_job_arrives(self):
        # create-then-wait：挂等期间本部门的闸门现在就会认领的待办来了——立刻结束（返回 []），
        # 不等到超时；盖巡检章；请求原样留在 pending（挂等不认领待办）
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        box, clock, sleep = self._clock()

        def sleep_then_job(s):
            sleep(s)
            if box[0] >= 2 * wake.WAIT_POLL:
                self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'C'})
        self.assertEqual(wake.wait(self.store, timeout=30.0, sleep=sleep_then_job, clock=clock, sid='sess_dk'), [])
        self.assertAlmostEqual(box[0], 2 * wake.WAIT_POLL)       # 第 3 次轮询看到待办就返回，没有等满 30 秒
        self.assertEqual(self.store.doorkeeper_of('zcode')['last_patrol'], box[0])
        self.assertEqual([r['name'] for r in self.store.pending_requests()], ['C'])
        self.assertEqual(self.store.claimed_requests(), [])

    def test_wait_returns_at_once_when_own_job_already_pending(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'C'})
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, sleep=sleep, clock=clock, sid='sess_dk'), [])
        self.assertEqual(box[0], 0.0)
        # 老用法（不传 sid，按 zcode 部门算）：同样立刻返回
        self.assertEqual(wake.wait(self.store, sleep=sleep, clock=clock), [])
        self.assertEqual(box[0], 0.0)

    def test_wait_ignores_other_harness_jobs(self):
        # 只有别部门的待办：不算，继续等到超时（不空手短路，同 test_wait_ignores_other_harness_pending_requests）
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.write_request({'kind': 'agent', 'harness': 'wb', 'name': 'W'})
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, timeout=1.0, sleep=sleep, clock=clock, sid='sess_dk'), [])
        self.assertTrue(1.0 <= box[0] <= 1.0 + wake.WAIT_POLL)
        self.assertEqual([r['name'] for r in self.store.pending_requests()], ['W'])

    def test_wait_ignores_harness_requests(self):
        # Task 10 起建 harness 请求不是闸门的待办（谁都不认领，登记走 doorkeeper-join）：
        # 挂等不为它让路，等满窗口；请求原地不动
        self.store.set_harness_doorkeeper('wb', 'sess_wb')
        self.store.write_request({'kind': 'harness', 'harness': 'chatgpt', 'token': 't'})
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, timeout=1.0, sleep=sleep, clock=clock, sid='sess_wb'), [])
        self.assertTrue(1.0 <= box[0] <= 1.0 + wake.WAIT_POLL)
        self.assertEqual(len(self.store.pending_requests()), 1)

    def test_wait_ignores_unreadable_pending_file(self):
        # pending 里的坏文件（不是 JSON、解不成 UTF-8）读不出：不算待办，不打断挂等——与闸门认领时原地跳过同一待遇
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        (self.store.requests_dir / 'pending' / 'bad.json').write_text('不是 JSON', encoding='utf-8')
        (self.store.requests_dir / 'pending' / 'zz-bad.json').write_bytes(b'\xff\xfe\xfa garbage')
        box, clock, sleep = self._clock()
        self.assertEqual(wake.wait(self.store, timeout=1.0, sleep=sleep, clock=clock, sid='sess_dk'), [])
        self.assertTrue(1.0 <= box[0] <= 1.0 + wake.WAIT_POLL)

    def test_budget_counts_from_patrol_when_only_jobs(self):
        # create-then-wait：只有创建待办时预算也从闸门放行那一刻起算——建 agent 花了 400 秒，
        # 挂等只剩 140 秒；预算用完后再挂等，立刻返回
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'C'})
        self.assertIsInstance(wake.gate(self.store, 'sess_dk', wake.PATROL_PROMPT, 'py', 'cli', ts=1000.0), str)
        self.assertEqual(self.store.doorkeeper_of('zcode')['wait_started'], 1000.0)
        box, clock, sleep = self._clock()
        box[0] = 1400.0
        self.assertEqual(wake.wait(self.store, sleep=sleep, clock=clock, sid='sess_dk'), [])
        self.assertTrue(1540.0 <= box[0] <= 1540.0 + wake.WAIT_POLL)
        box[0] = 1541.0
        self.assertEqual(wake.wait(self.store, sleep=sleep, clock=clock, sid='sess_dk'), [])
        self.assertEqual(box[0], 1541.0)


class TestGate(_WakeTest):

    PY, CLI = 'C:/py.exe', 'C:/cli.py'

    def setUp(self):
        super().setUp()
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        # ui4 裁定：先建一份新鲜的项目注册表——闸门会把到期同步块注进 parts[0]，
        # 原有安静轮断言（三段全空才拦）要求注册表不过期；需要同步块的用例自己删正本
        self.store.projects_add('a=%s=local' % UUID1)
        self.store.projects_commit()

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
        self.assertIsNone(self.store.doorkeeper_of('zcode')['wait_started'])    # 没放行：不起算预算
        self.assertIsNotNone(self.store.doorkeeper_of('zcode')['last_patrol'])  # 但记下了"值守还在"

    def test_request_is_claimed_and_rendered_without_content(self):
        self.request_for_a()
        text = self.gate(wake.PATROL_PROMPT)
        self.assertIn('有 1 个 agent 待唤醒', text)
        self.assertIn('A（会话 ID：sid-A）', text)
        self.assertIn(wake.TRIGGER, text)
        self.assertIn('%s "%s" wake-wait --timeout 540' % (self.PY, self.CLI), text)
        self.assertNotIn('秘密内容', text)
        self.assertEqual(self.store.pending_wake(), [])
        self.assertIsNotNone(self.store.doorkeeper_of('zcode')['wait_started'])  # 放行即起算本轮预算
        # R9：值守会话必须读投递的返回值，被拒时加载后重发——整段锚定，防止措辞被改弱
        self.assertIn('请先对上面每个会话各调用一次 SendToSession', text)
        self.assertIn(
            '然后，逐个检查 SendToSession 的返回值：只有 admission 是 accepted 才算送达。\n'
            '如果某个会话的 admission 是 rejected（原因多为 sessionNotFound：该会话空闲太久，已被应用卸载），'
            '就对该会话调用一次 OpenSession。\n'
            '必须等 OpenSession 的结果返回后，再单独对该会话重发一次同样的 SendToSession，不要把这两步放在同一批调用里。\n'
            '重发仍被拒就跳过它，继续处理下一个。其它返回值也算未送达：不要重试，直接处理下一个。', text)

    # ---- ui3：闸门认领创建请求并注入待办段（名单与请求都空才拦）----

    def agent_request(self, **over):
        """造一条界面会写的 agent 创建请求：表单值（名字/说明/能力）只进请求文件。"""
        rec = {'kind': 'agent', 'harness': 'zcode', 'name': '张三', 'desc': '表单里的说明',
               'caps_mode': 'manual', 'caps': [{'name': '表单能力', 'desc': '表单能力的说明'}]}
        rec.update(over)
        return self.store.write_request(rec)

    def test_gate_injects_jobs_without_form_values(self):
        # ①只有请求无名单：放行注入待办段；表单值一个字都不出现在注入文本里
        rec = self.agent_request()
        text = self.gate(wake.PATROL_PROMPT)
        self.assertIn('【link 值守】有 1 项操作待执行', text)
        self.assertIn('register --request %s' % rec['id'], text)
        for form_value in ('张三', '表单里的说明', '表单能力', '表单能力的说明'):
            self.assertNotIn(form_value, text)
        self.assertEqual([r['id'] for r in self.store.pending_requests()], [])    # 已认领
        self.assertEqual([r['id'] for r in self.store.claimed_requests()], [rec['id']])
        self.assertIsNotNone(self.store.doorkeeper_of('zcode')['wait_started'])    # 创建 agent：与有名单同样起算预算（create-then-wait）

    def test_gate_claims_each_request_once(self):
        # ②闸门只认领 pending：同一请求至多注入一次，第二轮拦下（请求已在 claimed 里）
        rec = self.agent_request()
        self.assertIn('【link 值守】有 1 项操作待执行', self.gate(wake.PATROL_PROMPT))
        verdict = self.gate(wake.PATROL_PROMPT)
        self.assertIsInstance(verdict, wake.Blocked)
        self.assertIn('也没有待执行的操作', verdict.reason)
        self.assertEqual([r['id'] for r in self.store.claimed_requests()], [rec['id']])

    def test_gate_blocks_other_harness_doorkeeper(self):
        # ③别的部门的值守收到巡检：只有 zcode 的名单与请求时拦下，一个都不认领；
        # 之后 wb 自己有名单时照常注入，注入里也没有 zcode 部门的请求
        self.store.set_harness_doorkeeper('wb', 'sess_wb')
        self.request_for_a()                                     # zcode 的唤醒名单
        rec = self.agent_request()                               # zcode 部门的创建请求
        verdict = wake.gate(self.store, 'sess_wb', wake.PATROL_PROMPT, self.PY, self.CLI)
        self.assertIsInstance(verdict, wake.Blocked)
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['A'])    # 名单没被抢
        self.assertEqual([r['id'] for r in self.store.pending_requests()], [rec['id']])  # 请求没被抢
        self.assertIsNotNone(self.store.doorkeeper_of('wb')['last_patrol'])   # wb 的巡检章照盖
        self.assertIsNone(self.store.doorkeeper_of('zcode')['last_patrol'])             # zcode 不受牵连
        self.register_wb('W', 'sid-W')
        self.store.request_wake('W', 'sid-W')                    # wb 自己的名单来了
        text = wake.gate(self.store, 'sess_wb', wake.PATROL_PROMPT, self.PY, self.CLI)
        self.assertIn('sid-W', text)                             # wb 的名单照常注入
        self.assertNotIn('操作待执行', text)                      # zcode 的请求一段都不出现
        self.assertNotIn('register --request %s' % rec['id'], text)
        self.assertEqual([r['id'] for r in self.store.pending_requests()], [rec['id']])  # 留给 zcode 值守

    def test_gate_jobs_before_roster_and_budget_started(self):
        # ④名单与请求并存：注入先待办后名单；有名单照旧起 wait_started
        self.request_for_a()
        self.agent_request()
        text = self.gate(wake.PATROL_PROMPT)
        self.assertLess(text.index('【link 值守】有 1 项操作待执行'),
                        text.index('【link 值守】有 1 个 agent 待唤醒'))
        self.assertIsNotNone(self.store.doorkeeper_of('zcode')['wait_started'])

    def test_gate_skips_unreadable_request(self):
        # ⑤承接 Task 2 评审指针：pending 里解不成 UTF-8 的文件让整轮认领抛
        # UnicodeDecodeError（ValueError）——闸门接住，这一轮的待办段按空处理；
        # 唤醒名单不被一个手改文件扣为人质，坏文件留在原地
        self.request_for_a()
        (self.store.requests_dir / 'pending' / 'bad.json').write_bytes(b'\xff\xfe\xfd')
        text = self.gate(wake.PATROL_PROMPT)                     # 不抛
        self.assertIn('【link 值守】有 1 个 agent 待唤醒', text)    # 名单照常注入
        self.assertNotIn('操作待执行', text)                      # 这轮没有待办段
        self.assertTrue((self.store.requests_dir / 'pending' / 'bad.json').exists())
        verdict = self.gate(wake.PATROL_PROMPT)                  # 名单已认领走、坏文件仍读不成
        self.assertIsInstance(verdict, wake.Blocked)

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
        self.store.update_harness_doorkeeper('zcode', ts=1000.0)                      # 登记后从没巡检过
        self.assertFalse(wake.patrol_stale(self.store, 'zcode', ts=1000.0 + wake.PATROL_STALE_SECONDS))
        self.assertTrue(wake.patrol_stale(self.store, 'zcode', ts=1000.0 + wake.PATROL_STALE_SECONDS + 1))
        self.store.update_harness_doorkeeper('zcode', last_patrol=2000.0)              # 巡检过：从那次算起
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

    def test_patrol_stale_corrects_for_clock_offset(self):
        # R38：登记是对面写的正本，巡检章按对面时钟盖——clock_offset（中心 − 对面）补上再比。
        # 两个方向都要补：慢钟的活值守不误判失联，快钟的死值守不漏判
        self.store.set_harness_doorkeeper('zcode', 'sess_z')
        # ①对面时钟慢 700 秒：其实 30 秒前刚巡检（原值看着像 730 秒前，不补差会误判失联）
        self.store.update_harness_doorkeeper('zcode', last_patrol=1000.0 - 730)
        self.assertTrue(wake.patrol_stale(self.store, 'zcode', ts=1000.0))    # 不补差：误判
        self.assertFalse(wake.patrol_stale(self.store, 'zcode', ts=1000.0, clock_offset=700.0))
        # ②对面时钟快 1200 秒：其实半小时前（原值看着像 500 秒前，不补差会漏判）
        self.store.update_harness_doorkeeper('zcode', last_patrol=1000.0 - 500)
        self.assertFalse(wake.patrol_stale(self.store, 'zcode', ts=1000.0))   # 不补差：漏判
        self.assertTrue(wake.patrol_stale(self.store, 'zcode', ts=1000.0, clock_offset=-1200.0))
        # ③缺省 0.0：不传 offset 与传 0.0 同判（本机部门的调用点不传）
        self.store.update_harness_doorkeeper('zcode', last_patrol=1000.0 - 700)
        self.assertTrue(wake.patrol_stale(self.store, 'zcode', ts=1000.0))
        self.assertTrue(wake.patrol_stale(self.store, 'zcode', ts=1000.0, clock_offset=0.0))
        # ④从没巡检过：从登记时间算起，同样补差
        self.store.set_harness_doorkeeper('w2', 'sess_w2')
        self.store.update_harness_doorkeeper('w2', ts=1000.0)
        self.assertTrue(wake.patrol_stale(self.store, 'w2', ts=1000.0 + wake.PATROL_STALE_SECONDS + 1))
        self.assertFalse(wake.patrol_stale(self.store, 'w2', ts=1000.0 + wake.PATROL_STALE_SECONDS + 1,
                                           clock_offset=700.0))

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

    # ---- ui4：项目清单同步块（注册表到期时注入 parts[0]，先同步后待办/名单）----

    def _drop_registry(self):
        """删掉正本：需要同步块的用例自己动手（setUp 已按裁定建好新鲜正本）。"""
        self.store.projects_path.unlink()

    def test_gate_injects_projects_sync_when_stale(self):
        self._drop_registry()
        out = self.gate(wake.PATROL_PROMPT)          # 没待办没名单、注册表缺失：不拦
        self.assertIsInstance(out, str)
        self.assertIn('先做项目清单同步', out)
        self.assertIn('projects-commit', out)

    def test_gate_sync_backoff_blocks_second_round(self):
        self._drop_registry()
        self.assertIsInstance(self.gate(wake.PATROL_PROMPT), str)   # 第一次：注入并记尝试
        self.assertIsInstance(self.gate(wake.PATROL_PROMPT), wake.Blocked)  # 退避窗内：安静轮照旧拦（值守失败不空烧）

    def test_gate_no_sync_when_fresh(self):
        self.store.projects_add('a=%s=local' % UUID1)
        self.store.projects_commit()
        self.assertIsInstance(self.gate(wake.PATROL_PROMPT), wake.Blocked)

    def test_gate_sync_block_precedes_jobs(self):
        self._drop_registry()
        self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'A',
                                  'desc': '', 'caps_mode': 'manual'})
        out = self.gate(wake.PATROL_PROMPT)
        self.assertLess(out.index('先做项目清单同步'), out.index('【link 值守】有'))

    # ---- create-then-wait：建完 agent 就挂等（有会被真正建出来的创建待办＝有名单同等待遇）----

    def test_gate_create_only_appends_wait_block(self):
        # create-then-wait：只有创建待办——起算预算；注入＝待办段（尾句指向挂等说明）＋空行＋挂等段
        rec = self.agent_request()
        text = self.gate(wake.PATROL_PROMPT)
        self.assertIsNotNone(self.store.doorkeeper_of('zcode')['wait_started'])
        self.assertEqual([r['id'] for r in self.store.claimed_requests()], [rec['id']])
        self.assertEqual(
            text,
            wake.render_jobs(self.store.claimed_requests(), self.PY, self.CLI, self.store,
                             wait_follows=True) + '\n\n' + wake.render_wait(self.PY, self.CLI))
        self.assertNotIn('没有名单就结束本轮', text)
        for form_value in ('张三', '表单里的说明', '表单能力', '表单能力的说明'):
            self.assertNotIn(form_value, text)

    def test_gate_create_with_unregistered_project_does_not_wait(self):
        # 创建待办的项目不在注册表里：整块跳过，没有 agent 会被建出来——不起预算、没有挂等段
        self.agent_request(project='没有这个项目')
        text = self.gate(wake.PATROL_PROMPT)
        self.assertIn('有 0 项操作待执行', text)
        self.assertIsNone(self.store.doorkeeper_of('zcode')['wait_started'])
        self.assertNotIn('进入挂等', text)
        self.assertTrue(text.endswith('没有名单就结束本轮。'))

    def test_gate_waits_when_at_least_one_create_renders(self):
        # 一批里两条创建待办、只有一条建得出来：建出来的那条就有要叫醒的人——照旧挂等
        self.agent_request(project='没有这个项目')
        ok = self.agent_request()
        text = self.gate(wake.PATROL_PROMPT)
        self.assertIn('有 1 项操作待执行', text)
        self.assertIn('register --request %s' % ok['id'], text)
        self.assertIn('进入挂等', text)
        self.assertIsNotNone(self.store.doorkeeper_of('zcode')['wait_started'])

    def test_gate_archive_only_and_harness_only_do_not_wait(self):
        rec = self.store.write_request({'kind': 'archive', 'name': 'A', 'session_id': 'sid-A', 'harness': 'zcode'})
        text = self.gate(wake.PATROL_PROMPT)
        self.assertEqual(text, wake.render_jobs([rec], self.PY, self.CLI, self.store))   # 与改前逐字相同
        self.assertIsNone(self.store.doorkeeper_of('zcode')['wait_started'])
        # Task 10 起 harness 请求不是闸门的待办（不认领、不注入）：只有它挂着的一轮照旧拦下
        self.store.write_request({'kind': 'harness', 'harness': 'wb', 'token': 'tok'})
        self.assertIsInstance(self.gate(wake.PATROL_PROMPT), wake.Blocked)

    def test_gate_archive_with_create_still_waits(self):
        # 归档与创建同在一批：归档不挂等、创建挂等——有创建就挂等
        self.store.write_request({'kind': 'archive', 'name': 'B', 'session_id': 'sid-B', 'harness': 'zcode'})
        self.agent_request()
        text = self.gate(wake.PATROL_PROMPT)
        self.assertIn('（归档会话 sid-B）', text)
        self.assertIn('进入挂等', text)
        self.assertIsNotNone(self.store.doorkeeper_of('zcode')['wait_started'])

    def test_gate_roster_and_create_injection_unchanged(self):
        # 名单与创建待办并存：注入与改前逐字相同——先待办（原尾句）后名单，没有挂等段
        self.request_for_a()
        rec = self.agent_request()
        text = self.gate(wake.PATROL_PROMPT)
        self.assertEqual(text, wake.render_jobs([rec], self.PY, self.CLI, self.store) + '\n\n'
                         + wake.render_wake([{'name': 'A', 'session_id': 'sid-A'}], self.PY, self.CLI))
        self.assertIsNotNone(self.store.doorkeeper_of('zcode')['wait_started'])

    def test_gate_roster_only_injection_unchanged(self):
        self.request_for_a()
        self.assertEqual(self.gate(wake.PATROL_PROMPT),
                         wake.render_wake([{'name': 'A', 'session_id': 'sid-A'}], self.PY, self.CLI))

    def test_gate_sync_block_then_jobs_then_wait(self):
        # 注册表过期：同步块在最前，待办段（尾句指向挂等）居中，挂等段最后
        self._drop_registry()
        rec = self.agent_request()
        text = self.gate(wake.PATROL_PROMPT)
        self.assertEqual(text, wake.projects_sync_block(self.PY, self.CLI) + '\n\n'
                         + wake.render_jobs([rec], self.PY, self.CLI, self.store, wait_follows=True)
                         + '\n\n' + wake.render_wait(self.PY, self.CLI))


class TestGateBreaker(_WakeTest):
    """熔断：值守自己的模型连续失败时，闸门在认领与拼装之前先问 breaker.admit——拦下（照盖巡检章、
    什么都不认领），或到了试探时刻放一条不带活的空巡检。"""

    PY, CLI = 'C:/py.exe', 'C:/cli.py'

    def setUp(self):
        super().setUp()
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.projects_add('a=%s=local' % UUID1)       # 新鲜的项目注册表：同步块不到期（同 TestGate.setUp）
        self.store.projects_commit()

    def gate(self, ts, prompt=wake.PATROL_PROMPT, sid='sess_dk'):
        return wake.gate(self.store, sid, prompt, self.PY, self.CLI, ts=ts)

    def breaker(self, **over):
        rec = {'session_id': 'sess_dk', 'since': 900.0, 'fails': 1, 'reason': 'server_error（HTTP 500）：x',
               'failed_at': 1000.0, 'next_probe': 1600.0, 'probe_now': False, 'probe_sent': None}
        rec.update(over)
        self.store.update_harness_doorkeeper('zcode', breaker=rec)
        return self.store.doorkeeper_of('zcode')

    def request_for_a(self):
        mail(self.store, 'A')
        make_idle(self.store, 'A', 1000.0)
        self.assertEqual(wake.sweep(self.store, ts=1000.0), 1)

    def test_blocks_and_claims_nothing_while_the_model_is_down(self):
        self.request_for_a()                                             # A 在等唤醒
        self.store.write_request({'kind': 'agent', 'harness': 'zcode', 'name': 'new'})   # 创建请求在等
        self.store.projects_path.unlink()                                # 项目清单也过期了（同步块本该注入）
        self.breaker()
        verdict = self.gate(1005.0)
        self.assertIsInstance(verdict, wake.Blocked)
        self.assertEqual(verdict.reason, '[link] 值守巡检：值守模型故障，本轮拦下（下次试探在 9 分钟后）。')
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['A'])         # 名单没被认领
        self.assertEqual(len(self.store.pending_requests()), 1)                        # 请求没被认领
        self.assertIsNone(self.store.doorkeeper_of('zcode')['wait_started'])           # 没放行：不起算预算
        self.assertEqual(self.store.doorkeeper_of('zcode')['last_patrol'], 1005.0)     # 巡检章照盖（不报失联）
        self.assertFalse(self.store.projects_attempt_path.exists())                    # 同步也没被触发

    def test_bare_probe_goes_out_at_the_appointed_time(self):
        self.request_for_a()
        self.breaker()
        self.assertIsNone(self.gate(1600.0))                 # 不注入任何文本：模型只看到巡检提示原句
        self.assertEqual([r['name'] for r in self.store.pending_wake()], ['A'])         # 试探不认领
        dk = self.store.doorkeeper_of('zcode')
        self.assertIsNone(dk['wait_started'])
        self.assertEqual(dk['last_patrol'], 1600.0)
        self.assertEqual((dk['breaker']['probe_sent'], dk['breaker']['next_probe'], dk['breaker']['probe_now']),
                         (1600.0, 1600.0 + breaker.PROBE_INTERVAL, False))

    def test_refresh_releases_a_probe_early(self):
        self.breaker(probe_now=True)
        self.assertIsNone(self.gate(1005.0))
        self.assertFalse(self.store.doorkeeper_of('zcode')['breaker']['probe_now'])

    def test_probe_in_flight_blocks(self):
        self.breaker(probe_sent=1000.0, next_probe=2800.0)
        verdict = self.gate(1010.0)
        self.assertIsInstance(verdict, wake.Blocked)
        self.assertIn('试探还没有结果', verdict.reason)

    def test_a_probe_that_never_reports_falls_back_to_todays_behavior(self):
        self.request_for_a()
        self.breaker(probe_sent=1000.0, next_probe=2800.0)
        text = self.gate(1000.0 + breaker.PROBE_RESULT_WAIT + 1.0)
        self.assertIsInstance(text, str)                     # 当作没有熔断：照旧认领并注入名单
        self.assertIn('有 1 个 agent 待唤醒', text)
        self.assertEqual(self.store.pending_wake(), [])
        self.assertIsNone(self.store.doorkeeper_of('zcode')['breaker'])

    def test_breaker_of_a_previous_session_is_discarded(self):
        self.breaker(session_id='sess_old')
        verdict = self.gate(1005.0)
        self.assertIsInstance(verdict, wake.Blocked)         # 没有待办：走的是原来的「安静轮」那一句
        self.assertIn('没有待唤醒的 agent', verdict.reason)
        self.assertIsNone(self.store.doorkeeper_of('zcode')['breaker'])

    def test_malformed_breaker_does_not_block(self):
        self.store.update_harness_doorkeeper('zcode', breaker={'fails': 'many'})
        verdict = self.gate(1005.0)
        self.assertIsInstance(verdict, wake.Blocked)
        self.assertIn('没有待唤醒的 agent', verdict.reason)  # 拦它的是「没有活」，不是熔断

    def test_ordinary_prompts_are_untouched_while_tripped(self):
        self.breaker()
        self.assertIsNone(self.gate(1005.0, prompt='你好'))
        self.assertIsNone(self.store.doorkeeper_of('zcode')['last_patrol'])   # 不是巡检：熔断这一段根本不跑


class TestDoorWait(_WakeTest):
    """Task 7：gate 的认领＋拼装抽成 patrol_text，doorkeeper-wait 后台挂等。"""

    PY, CLI = 'C:/py.exe', 'C:/cli.py'

    def setUp(self):
        super().setUp()
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        # 与 TestGate 同夹具：先建一份新鲜的项目注册表，免得同步块插进 jobs 段前
        self.store.projects_add('a=%s=local' % UUID1)
        self.store.projects_commit()

    def _one_pending_agent_request(self):
        """造一条可被认领的 agent 创建请求（同 TestGate.agent_request 的形状，无 machine → zcode 部门）。
        编号固定住：相等回归用例拿两次注入文本逐字比，随机编号会让它们只差编号。"""
        with mock.patch('link.store.new_id', return_value='req1'):
            return self.store.write_request({
                'kind': 'agent', 'harness': 'zcode', 'name': '张三', 'desc': '表单里的说明',
                'caps_mode': 'manual', 'caps': [{'name': '表单能力', 'desc': '表单能力的说明'}]})

    def test_patrol_text_equals_gate_injection(self):
        # gate 重构的回归：同样的夹具下 gate(巡检提示) 的注入文本 == patrol_text(...)。
        # 认领会把待办销账，所以两次调用各建一条待办（夹具照 TestGate 里建待办的样子）
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self._one_pending_agent_request()
        text = wake.patrol_text(self.store, 'zcode', 'py', 'cli', ts=1000.0)
        self._one_pending_agent_request()
        gate_text = wake.gate(self.store, 'sess_dk', wake.PATROL_PROMPT, 'py', 'cli', ts=1000.0)
        self.assertEqual(text, gate_text)
        self.assertEqual(wake.patrol_text(self.store, 'zcode', 'py', 'cli', ts=1001.0), None)  # 空 → None
        self.assertIsInstance(wake.gate(self.store, 'sess_dk', wake.PATROL_PROMPT, 'py', 'cli',
                                        ts=1002.0), wake.Blocked)

    def test_doorkeeper_wait_returns_jobs_text(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self._one_pending_agent_request()
        text = wake.doorkeeper_wait(self.store, 'sess_dk', 'py', 'cli', timeout=5.0)
        self.assertTrue(text.startswith('【link 值守】有 1 项操作待执行'))

    def test_doorkeeper_wait_timeout_hint_and_heartbeat(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        now = [0.0]
        text = wake.doorkeeper_wait(self.store, 'sess_dk', 'py', 'cli', timeout=35.0,
                                    sleep=lambda s: now.__setitem__(0, now[0] + s),
                                    clock=lambda: now[0])
        self.assertEqual(text, wake.WAIT_TIMEOUT_HINT)
        # 心跳：0 秒盖一次，到 30 秒又盖一次（≤ HEARTBEAT_INTERVAL），35 秒超时不再盖
        self.assertAlmostEqual(self.store.doorkeeper_of('zcode')['last_patrol'], 30.0, places=3)

    def test_doorkeeper_wait_stops_when_doorkeeper_changes(self):
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        self.store.set_harness_doorkeeper('zcode', 'sess_other')   # 换了值守会话
        text = wake.doorkeeper_wait(self.store, 'sess_dk', 'py', 'cli', timeout=5.0,
                                    sleep=lambda s: None, clock=lambda: 0.0)
        self.assertEqual(text, wake.WAIT_STOPPED_HINT)

    def test_patrol_text_swallows_corrupt_request_file(self):
        # Review Focus 4：非 UTF-8 请求文件不能让挂等抛异常（同 gate 的旧兜底）
        self.store.set_harness_doorkeeper('zcode', 'sess_dk')
        (self.store.requests_dir / 'pending' / 'bad.json').write_bytes(b'\xff\xfe')
        self.assertIsNone(wake.patrol_text(self.store, 'zcode', 'py', 'cli', ts=1000.0))


class TestTemplates(unittest.TestCase):
    """ui3：render_jobs 与 opening_prompt_harness 的逐字模板（brief Step 3＋终审裁定）。

    替换只发生在受控占位符上：PY/CLI/请求编号/部门名/令牌/条数/会话 ID。
    agent 行的标签不带名字——表单值（名字/说明/能力）不进任何注入文本（设计 §5.7
    防注入，brief 测试①）；任务由请求编号标识，register --request 从请求文件读。
    """

    PY, CLI = 'C:/py.exe', 'C:/cli.py'

    def test_render_jobs_manual_agent_template(self):
        jobs = [{'id': 'r1', 'kind': 'agent', 'harness': 'zcode', 'name': '张三',
                 'caps_mode': 'manual'}]
        expected = '\n'.join([
            '【link 值守】有 1 项操作待执行：',
            '- 请求编号 r1（创建 agent）：调用 CreateSession，project 参数传你所在的项目'
            '（可用 ListProjects 查到），prompt 必须原样使用下面这一段（别的参数都不要传）：',
            '你是 link_anything 的 agent。用 Bash 运行 "C:/py.exe" "C:/cli.py" '
            'register --request r1，注册完成后按输出里「建议：」开头的那一行调用 RenameSession '
            '工具改本会话标题，然后结束本轮，不要做别的。',
            '全部处理完后：下面有唤醒名单就按名单下方的说明执行；没有名单就结束本轮。',
        ])
        self.assertEqual(wake.render_jobs(jobs, self.PY, self.CLI), expected)

    def test_render_jobs_auto_agent_template(self):
        jobs = [{'id': 'r2', 'kind': 'agent', 'harness': 'wb', 'name': '代言人',
                 'caps_mode': 'auto'}]
        expected = '\n'.join([
            '【link 值守】有 1 项操作待执行：',
            '- 请求编号 r2（创建 agent）：调用 CreateSession，project 参数传你所在的项目'
            '（可用 ListProjects 查到），prompt 必须原样使用下面这一段（别的参数都不要传）：',
            '你是 link_anything 的 agent。先用 Bash 运行 "C:/py.exe" "C:/cli.py" '
            'register --request r2。',
            '注册完成后：探索当前工作目录的仓库（README、设计文档、目录结构），总结你能回答什么，'
            '再用 Bash 运行 "C:/py.exe" "C:/cli.py" caps --add "名字=说明"（一条一项、可重复）'
            '自我声明 3～8 条能力项——说明里不要写路径、会话 ID——然后按 register 输出里'
            '「建议：」开头的那一行调用 RenameSession 工具改本会话标题，最后结束本轮。',
            '全部处理完后：下面有唤醒名单就按名单下方的说明执行；没有名单就结束本轮。',
        ])
        self.assertEqual(wake.render_jobs(jobs, self.PY, self.CLI), expected)

    def test_agent_prompt_manual_rename_step(self):
        # ui4：manual 档全文（brief 逐字）——注册后按 register 输出里「建议：」开头的那一行
        # 自改名；改名步骤按标记（「建议：」）引用，不按行位置，模板里无表单值
        self.assertEqual(wake._agent_prompt('r1', self.PY, self.CLI, 'manual'),
            '你是 link_anything 的 agent。用 Bash 运行 "%s" "%s" register --request r1，'
            '注册完成后按输出里「建议：」开头的那一行调用 RenameSession 工具改本会话标题，'
            '然后结束本轮，不要做别的。' % (self.PY, self.CLI))

    def test_agent_prompt_auto_rename_step(self):
        # ui4：auto 档第 1 行不动，第 2 行末尾插自改名步骤（brief 逐字）
        p = wake._agent_prompt('r1', self.PY, self.CLI, 'auto')
        self.assertIn('然后按 register 输出里「建议：」开头的那一行调用 RenameSession 工具'
                      '改本会话标题，最后结束本轮。', p)
        self.assertTrue(p.startswith('你是 link_anything 的 agent。先用 Bash 运行 '))

    def test_render_jobs_harness_block_and_opening_prompt_harness_template(self):
        # Task 10 起 harness 请求不再进值守注入：render_jobs 整块跳过（0 项）；
        # 开场白换成贴话版（新机器上的 ZCode 会话自己跑 doorkeeper-join 凭令牌登记）
        jobs = [{'id': 'r3', 'kind': 'harness', 'harness': 'wb', 'token': 'tok-1'}]
        self.assertTrue(wake.render_jobs(jobs, self.PY, self.CLI).startswith(
            '【link 值守】有 0 项操作待执行：'))
        opening = wake.opening_prompt_harness('OFFICE-PC', 'OFFICE-PC', 'zcode', 'tok-1',
                                              self.PY, self.CLI)
        expected_opening = '\n'.join([
            '你是 link_anything OFFICE-PC 机器上 zcode 部门的守护会话。你不是 agent：不要注册、不要发消息、'
            '不要参与任何拓扑。',
            '现在只做下面三步，不做任何别的事。',
            '',
            '第 1 步：用 Bash 运行下面这条命令：',
            '"C:/py.exe" "C:/cli.py" doorkeeper-join --machine OFFICE-PC --harness zcode --token tok-1',
            '',
            '第 2 步：调用 CronCreate 新建定时任务，只用下面四个参数，必须原样使用：',
            'title="link 值守巡检 每分钟"',
            'cron="* * * * *"',
            'recurring=true',
            'prompt="%s"' % wake.PATROL_PROMPT,
            '',
            '第 3 步：只回复「已就绪」，然后结束本轮。',
            '',
            '之后的规则：每分钟会收到一条以「%s」开头的提示。上下文里没有「【link 值守】」'
            '的名单时，只回复 OK，不要调用任何工具；有名单时，严格按名单下方的说明执行。'
            % wake.PATROL_MARKER,
        ])
        self.assertEqual(opening, expected_opening)

    def test_opening_prompt_harness_source_verbatim(self):
        text = wake.opening_prompt_harness_source(
            '171docker', '171docker', 'zcode', 'tok', '/usr/bin/python3',
            '/root/.link_anything/link/cli.py')
        self.assertEqual(text, '\n'.join([
            '你是 link_anything 171docker 机器上 zcode 部门的守护会话。你不是 agent：不要注册、不要发消息、不要参与任何拓扑。',
            '现在只做下面两步，不做任何别的事。',
            '',
            '第 1 步：用 Bash 运行下面这条命令：',
            '"/usr/bin/python3" "/root/.link_anything/link/cli.py" doorkeeper-join --machine 171docker --harness zcode --token tok',
            '',
            '第 2 步：用 Bash 运行下面这条命令，并且设 run_in_background=true（后台运行，不要等它）：',
            '"/usr/bin/python3" "/root/.link_anything/link/cli.py" doorkeeper-wait --timeout 1800',
            '然后只回复「已就绪」，结束本轮。',
            '',
            '之后的规则：',
            '- 每当收到以「【link 值守】」开头的文本（来自后台任务的返回，或来自用户消息），严格按它下面的说明执行，不要做它没要求的事。',
            '- 每轮把该做的全部做完之后（包括最后一条按说明执行的命令），再用 Bash 以后台方式运行同一条 doorkeeper-wait --timeout 1800 命令一次，然后结束本轮。',
            '- 若后台任务返回的是挂等超时或出错提示：不要做别的，重新以后台方式运行同一条 doorkeeper-wait --timeout 1800 命令，然后结束本轮。',
        ]))
        self.assertNotIn('CronCreate', text)
        from link import cli
        self.assertTrue(cli._is_opening_prompt(text))

    def test_leave_prompt_harness_source_verbatim(self):
        text = wake.leave_prompt_harness_source(
            '171docker', '171docker', 'zcode', 'tok', '/usr/bin/python3',
            '/root/.link_anything/link/cli.py', ['sess-a', 'sess-b'], 'sess-dk')
        self.assertEqual(text, '\n'.join([
            '你是 link_anything 171docker 机器上 zcode 部门的守护会话，操作者要删除这个 harness。请按下面的步骤收尾，不做任何别的事。',
            '',
            '第 1 步：对下面每一个会话各调用一次 SetSessionArchived（archived 填 true）：',
            '- sess-a',
            '- sess-b',
            '',
            '第 2 步：用 Bash 运行下面这条命令（报错也继续做第 3 步）：',
            '"/usr/bin/python3" "/root/.link_anything/link/cli.py" doorkeeper-leave --machine 171docker --harness zcode --token tok',
            '',
            '第 3 步：对会话 sess-dk 调用 SetSessionArchived（archived 填 true）——这就是你自己的会话。',
        ]))
        self.assertNotIn('Cron', text)

    def test_leave_prompt_harness_source_empty_sessions_and_bad_doorkeeper_sid(self):
        text = wake.leave_prompt_harness_source(
            '171docker', '171docker', 'zcode', 'tok', '/usr/bin/python3',
            '/root/.link_anything/link/cli.py', [], None)
        self.assertEqual(text, '\n'.join([
            '你是 link_anything 171docker 机器上 zcode 部门的守护会话，操作者要删除这个 harness。请按下面的步骤收尾，不做任何别的事。',
            '',
            '第 1 步：对下面每一个会话各调用一次 SetSessionArchived（archived 填 true）：',
            '（一个都没有就跳过这一步。）',
            '',
            '第 2 步：用 Bash 运行下面这条命令（报错也继续做第 3 步）：',
            '"/usr/bin/python3" "/root/.link_anything/link/cli.py" doorkeeper-leave --machine 171docker --harness zcode --token tok',
            '',
            '第 3 步：对你自己这个会话调用 SetSessionArchived（archived 填 true）。',
        ]))
        # 不合法（not valid_key）的 doorkeeper_sid 同样是「你自己这个会话」那支
        bad = wake.leave_prompt_harness_source(
            '171docker', '171docker', 'zcode', 'tok', '/usr/bin/python3',
            '/root/.link_anything/link/cli.py', [], '../bad')
        self.assertTrue(bad.endswith(
            '第 3 步：对你自己这个会话调用 SetSessionArchived（archived 填 true）。'))

    def test_render_jobs_ignores_harness_delete_requests(self):
        # Task 11：删 harness 的请求同样不进值守注入（认领只搬 agent／archive，登记走
        # doorkeeper-leave 销账）——整块跳过、0 项
        jobs = [{'id': '1-d', 'kind': 'harness-delete', 'machine': 'local', 'harness': 'zcode',
                 'token': 'tok', 'sessions': [], 'doorkeeper_sid': 'sess-dk'}]
        self.assertTrue(wake.render_jobs(jobs, self.PY, self.CLI).startswith(
            '【link 值守】有 0 项操作待执行：'))

    def test_render_jobs_archive_block_template(self):
        jobs = [{'id': 'r4', 'kind': 'archive', 'name': 'A', 'session_id': 'sid-A',
                 'harness': 'zcode'}]
        expected = '\n'.join([
            '【link 值守】有 1 项操作待执行：',
            '- 请求编号 r4（归档会话 sid-A）：对会话 sid-A 调用 SetSessionArchived'
            '（archived 填 true），完成后用 Bash 运行 "C:/py.exe" "C:/cli.py" request-done r4。',
            '全部处理完后：下面有唤醒名单就按名单下方的说明执行；没有名单就结束本轮。',
        ])
        self.assertEqual(wake.render_jobs(jobs, self.PY, self.CLI), expected)

    def test_render_jobs_sorts_by_request_id(self):
        jobs = [{'id': 'r2', 'kind': 'archive', 'session_id': 'sid-2'},
                {'id': 'r1', 'kind': 'archive', 'session_id': 'sid-1'}]
        text = wake.render_jobs(jobs, self.PY, self.CLI)
        self.assertIn('有 2 项操作待执行', text)
        self.assertLess(text.index('请求编号 r1'), text.index('请求编号 r2'))

    def test_render_jobs_never_raises_on_hand_edited_records(self):
        # 手改过的记录：缺字段、类型不对、认不出的 kind——渲染不抛；字段按「?」兜底，
        # 认不出的 kind 整块跳过且不进条数，缺 caps_mode 按 manual 档（保守的一档）；
        # Task 10 起建 harness 的请求也不再注入（与认不出的 kind 同待遇：整块跳过）
        jobs = [{'kind': 'archive'},                                   # 缺 id 与 session_id
                {'id': 'r8', 'kind': 'weird', 'harness': 'zcode'},     # 认不出的 kind：跳过
                {'id': 'r9', 'kind': 'agent', 'harness': 'zcode'},     # 缺 caps_mode：manual
                {'id': 42, 'kind': 'harness', 'harness': 'wb', 'token': 'tok'}]  # harness：跳过
        text = wake.render_jobs(jobs, self.PY, self.CLI)
        self.assertIn('有 2 项操作待执行', text)
        self.assertIn('（归档会话 ?）：对会话 ? 调用', text)
        self.assertIn('（创建 agent）：', text)
        self.assertIn('register --request r9，注册完成后', text)   # 缺 caps_mode：manual 档
        self.assertNotIn('doorkeeper-join', text)

    def test_projects_sync_block_text(self):
        self.assertEqual(wake.projects_sync_block(self.PY, self.CLI), (
            '先做项目清单同步，三步：\n'
            '第 1 步：调用 ListProjects。\n'
            '第 2 步：对返回的每一个项目，用 Bash 运行一条命令（一项一条，参数整体带引号）：\n'
            '"%s" "%s" projects-add "标题=projectId=sourceServerId"\n'
            '第 3 步：全部运行完后，用 Bash 运行 "%s" "%s" projects-commit'
        ) % (self.PY, self.CLI, self.PY, self.CLI))

    def test_render_wake_golden(self):
        # create-then-wait：名单段整段金样——真机上值守的小模型逐字照做过，抽取公共行（DELIVER_CHECKS）前后必须一字不差
        expected = '\n'.join([
            '【link 值守】有 1 个 agent 待唤醒：',
            '- A（会话 ID：sid-A）',
            '',
            '请先对上面每个会话各调用一次 SendToSession，prompt 必须原样使用下面这一句（不要改写、不要附加内容）：',
            '【link 值守唤醒】请处理收件箱中的新消息；若没有新消息，无需任何操作。',
            '',
            '然后，逐个检查 SendToSession 的返回值：只有 admission 是 accepted 才算送达。',
            '如果某个会话的 admission 是 rejected（原因多为 sessionNotFound：该会话空闲太久，已被应用卸载），就对该会话调用一次 OpenSession。',
            '必须等 OpenSession 的结果返回后，再单独对该会话重发一次同样的 SendToSession，不要把这两步放在同一批调用里。',
            '重发仍被拒就跳过它，继续处理下一个。其它返回值也算未送达：不要重试，直接处理下一个。',
            '',
            '全部处理完后，用 Bash 运行下面这条命令，并把 Bash 的 timeout 设为 600000 毫秒：',
            'C:/py.exe "C:/cli.py" wake-wait --timeout 540',
            '它最多等 540 秒，本轮的总挂等预算也是 540 秒。输出非空名单：同样处理后再运行一次这条命令；',
            '输出 []：本轮预算用完，直接结束本轮。',
        ])
        self.assertEqual(wake.render_wake([{'name': 'A', 'session_id': 'sid-A'}], self.PY, self.CLI), expected)

    def test_render_wait_template(self):
        # create-then-wait：挂等段逐字模板——自包含（wake-wait → 非空名单怎么投递 → 再来一次；[] 结束本轮）
        expected = '\n'.join([
            '【link 值守】上面的操作全部完成后，进入挂等：',
            '用 Bash 运行下面这条命令，并把 Bash 的 timeout 设为 600000 毫秒：',
            'C:/py.exe "C:/cli.py" wake-wait --timeout 540',
            '它最多等 540 秒，本轮的总挂等预算也是 540 秒。输出是非空名单（JSON 数组，每项的 name 是 agent 名、'
            'session_id 是它的会话 ID）：对名单里的每个会话各调用一次 SendToSession，'
            'prompt 必须原样使用下面这一句（不要改写、不要附加内容）：',
            '【link 值守唤醒】请处理收件箱中的新消息；若没有新消息，无需任何操作。',
            '',
            '然后，逐个检查 SendToSession 的返回值：只有 admission 是 accepted 才算送达。',
            '如果某个会话的 admission 是 rejected（原因多为 sessionNotFound：该会话空闲太久，已被应用卸载），就对该会话调用一次 OpenSession。',
            '必须等 OpenSession 的结果返回后，再单独对该会话重发一次同样的 SendToSession，不要把这两步放在同一批调用里。',
            '重发仍被拒就跳过它，继续处理下一个。其它返回值也算未送达：不要重试，直接处理下一个。',
            '',
            '全部处理完后，再运行一次上面这条 wake-wait 命令。',
            '输出 []：本轮挂等结束，直接结束本轮。',
        ])
        self.assertEqual(wake.render_wait(self.PY, self.CLI), expected)

    def test_render_jobs_wait_follows_changes_only_closing_line(self):
        jobs = [{'id': 'r4', 'kind': 'archive', 'name': 'A', 'session_id': 'sid-A',
                 'harness': 'zcode'}]
        before = wake.render_jobs(jobs, self.PY, self.CLI)
        after = wake.render_jobs(jobs, self.PY, self.CLI, wait_follows=True)
        self.assertEqual(after.split('\n')[:-1], before.split('\n')[:-1])     # 只有最后一句不同
        self.assertTrue(after.endswith('全部处理完后：下面有唤醒名单就按名单下方的说明执行；'
                                       '没有名单就按下面的挂等说明执行。'))


class TestRenderJobsProjects(unittest.TestCase):
    """ui4：render_jobs 按项目渲染——请求带 project（注册表标题）时，agent 块的项目行换成
    注册表里的 CreateSession project 对象字面量（受控值：kind/projectId/sourceServerId；
    标题本身不进注入，设计 §5.7 防注入）；标题在注册表里找不到时整块跳过且不进条数
    （与认不出的 kind 同待遇）；没有 project、非字符串、store 为 None（当没有注册表）
    时一律默认档。"""

    PY, CLI = 'C:/py.exe', 'C:/cli.py'

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name))

    def test_render_jobs_agent_with_project_object(self):
        self.store.projects_add('changan=%s=local' % UUID2)
        self.store.projects_commit()
        jobs = [{'id': 'r1', 'kind': 'agent', 'caps_mode': 'manual', 'project': 'changan'}]
        out = wake.render_jobs(jobs, self.PY, self.CLI, self.store)
        self.assertIn('project 参数原样传 {"kind": "app", "projectId": "%s", '
                      '"sourceServerId": "local"}，' % UUID2, out)

    def test_render_jobs_agent_without_project_keeps_default_line(self):
        jobs = [{'id': 'r1', 'kind': 'agent', 'caps_mode': 'manual'}]
        out = wake.render_jobs(jobs, self.PY, self.CLI, self.store)
        self.assertIn('project 参数传你所在的项目（可用 ListProjects 查到），', out)

    def test_render_jobs_skips_agent_when_project_missing_from_registry(self):
        self.store.projects_add('a=%s=local' % UUID1)
        self.store.projects_commit()
        jobs = [{'id': 'r1', 'kind': 'agent', 'caps_mode': 'manual', 'project': '已删项目'},
                {'id': 'r2', 'kind': 'agent', 'caps_mode': 'manual'}]
        out = wake.render_jobs(jobs, self.PY, self.CLI, self.store)
        self.assertNotIn('r1', out)
        self.assertIn('有 1 项操作', out)   # 跳过的不进条数

    def test_render_jobs_agent_nonstring_project_renders_default(self):
        # 终审补测③：project 不是字符串（手改过的请求记录）走默认档项目行，不查注册表
        jobs = [{'id': 'r1', 'kind': 'agent', 'caps_mode': 'manual', 'project': 42}]
        out = wake.render_jobs(jobs, self.PY, self.CLI, self.store)
        self.assertIn('project 参数传你所在的项目（可用 ListProjects 查到），', out)

    def test_render_jobs_store_none_renders_default(self):
        jobs = [{'id': 'r1', 'kind': 'agent', 'caps_mode': 'manual', 'project': 'changan'}]
        out = wake.render_jobs(jobs, self.PY, self.CLI, None)
        self.assertIn('project 参数传你所在的项目', out)


if __name__ == '__main__':
    unittest.main()
