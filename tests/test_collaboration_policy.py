"""在隔离监控和真实配对表上验证接收端授权，不投递原生任务。"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier, Event
import unittest

from link import collaboration_guard, device_pairs
from tests import test_collaboration
from tests.test_desktop_consultation import wait_until

WRITE = dict(tool='write_file', target='demo.txt', args={'content': '60'}, effect='write')
TESTS = dict(tool='run_tests', target='.', args={'argv': ['pytest', '-q']}, effect='execute')
READ = dict(tool='read_file', target='demo.txt', args={}, effect='read')
REQUEST = '查采集频率，低于 60 Hz 就改到 60 Hz'


class CollaborationPolicyTest(unittest.TestCase):
    def setUp(self):
        case = self.case = test_collaboration.CollaborationTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.receiver = case.right
        self.demo = case.root / 'demo.txt'
        self.demo.write_text('30', encoding='utf-8')
        self.verified = {}
        case.runtime.verify_work = self.verify
        case.runtime.inspect_message = self.inspect

    def verify(self, row, original):
        # 以本机已核实的任务为准，核验端不能接收模型提案、反问、引用或查询结果。
        self.assertNotIn('queries', original)
        self.assertNotIn('clarifications', original)
        self.assertNotIn('operation', original)
        self.assertNotIn('approved', original)
        return self.verified.get((row['key'], original['message_id']), [])

    def inspect(self, row, event):
        if not event.get('queries'):
            return dict(kind='query', query=READ)
        data, = event['queries']
        self.assertEqual(data['query'], READ)
        text = data['result']['text']
        if event['body'] == '只查询' or text == '60':
            return dict(kind='answer', body=text + ' Hz')
        return dict(kind='proposal', operation=WRITE, body='已查到 ' + text + ' Hz')

    def policy(self, key, value):
        case = self.case
        scope = case.first.scope if key == case.a else case.second.scope
        with case.monitor.lock, case.monitor.db as db:
            card = device_pairs.bindings(db, scope)[key]
            device_pairs.set_policy(db, scope, key, card['card_revision'], value)

    def send(self, pair='ax', body=REQUEST, operations=(WRITE,)):
        case = self.case
        mid = case.left.send(case.b if pair == 'bx' else case.a, pair, body, 'original')
        self.verified[case.y if pair == 'ay' else case.x, mid] = list(operations)
        return mid

    def waiting(self, mid, previous=None):
        def pending():
            rec = self.receiver.records.get(mid, {})
            if self.receiver.workers or rec.get('state') != 'waiting_confirmation':
                return None
            decision = rec.get('decision_id')
            return decision if decision != previous else None

        self.case.until(lambda: self.case.state(mid) == 'waiting_confirmation')
        self.case.until(pending)
        return pending()

    def review(self, mid, operation, service=None):
        service = service or self.receiver
        with service.monitor.lock:
            rec = service.records[mid]
            row = dict(service.monitor.rows[rec['key']])
            operations = self.verified[row['key'], mid]
            return service._authorize_work(rec, row, operation, operations)

    def test_three_modes_same_message(self):
        authorize = collaboration_guard.authorize
        policies = ['deny', 'confirm', 'allow']
        read_results = [authorize(p, 'read', False) for p in policies]
        write_results = [authorize(p, 'work', False) for p in policies]
        assert read_results == ["proceed"] * 3
        assert write_results == ["deny", "wait", "proceed"]
        self.assertEqual(authorize('deny', 'work', True), 'deny')
        self.assertEqual(authorize('confirm', 'work', True), 'proceed')
        self.assertEqual(authorize('confirm', 'work', 1), 'wait')
        self.assertEqual(authorize('allow', 'blocked', True), 'deny')
        self.assertEqual(authorize('unknown', 'work', True), 'deny')
        case = self.case
        for mode in policies:
            self.policy(case.x, mode)
            mid = self.send(body='只查询', operations=())
            case.until(lambda: case.state(mid) == 'completed')
            self.assertEqual(case.left.collect(case.a, mid)['body'], '30 Hz')
        self.demo.write_text('60', encoding='utf-8')
        mid = self.send()
        case.until(lambda: case.state(mid) == 'completed')
        self.assertEqual(case.left.collect(case.a, mid)['body'], '60 Hz')
        self.assertTrue(all('queries' not in e and 'decision_id' not in e for e in case.sent))

    def test_policy_race_and_scope(self):
        case = self.case
        mid = self.send(operations=(WRITE, TESTS))
        first = self.waiting(mid)
        self.policy(case.x, 'allow')
        case.pump()
        self.assertEqual(self.review(mid, WRITE), 'wait')
        self.assertEqual(self.receiver.records[mid]['decision_id'], first)
        self.policy(case.x, 'confirm')
        self.receiver.decide(mid, first, True)
        self.assertEqual(self.review(mid, WRITE), 'proceed')
        self.assertEqual(self.review(mid, TESTS), 'proceed')
        extra = dict(WRITE, target='more.txt')
        self.verified[case.x, mid].append(extra)
        second = self.waiting(mid, first)
        with self.assertRaises(ValueError):
            self.receiver.decide(mid, first, True)
        self.receiver.decide(mid, second, True)
        self.assertEqual(self.review(mid, extra), 'proceed')
        self.assertEqual(self.review(mid, dict(WRITE, args={'content': '90'})), 'unavailable')
        self.policy(case.x, 'deny')
        self.assertEqual(self.review(mid, WRITE), 'deny')
        case.until(lambda: case.state(mid) == 'declined')
        self.assertIn('30 Hz', case.left.collect(case.a, mid)['body'])

    def test_policy_per_receiver_in_both_directions(self):
        case = self.case
        self.policy(case.x, 'allow')
        self.policy(case.y, 'deny')
        first, other, refused = self.send(), self.send('bx'), self.send('ay')
        for event in case.first.events:
            self.receiver.receive(event)
        self.assertEqual(self.review(first, WRITE), 'proceed')
        self.assertEqual(self.review(first, TESTS), 'unavailable')
        self.assertEqual(self.review(first, dict(WRITE, args={'content': '0'})), 'unavailable')
        self.assertEqual(self.review(other, WRITE), 'proceed')
        self.assertEqual(self.review(refused, WRITE), 'deny')
        # 发起轮次已结束，反向请求在另一轮独立核验，不形成双方互等。
        case.runtime.turns[case.a] = 'later'
        back = case.right.send(case.x, 'ax', REQUEST, 'original')
        self.verified[case.a, back] = [WRITE]
        case.left.receive(case.second.events[-1])
        self.assertEqual(self.review(back, WRITE, case.left), 'wait')
        self.policy(case.x, 'confirm')
        self.assertEqual(self.review(first, WRITE), 'wait')
        self.assertEqual(self.review(other, WRITE), 'wait')
        self.assertNotEqual(self.receiver.records[first]['decision_id'],
                            self.receiver.records[other]['decision_id'])

    def test_decline_and_tightening_preserve_information(self):
        case = self.case
        for action in ('reject', 'tighten', 'deny'):
            mid = self.send()
            if action != 'deny':
                decision = self.waiting(mid)
                if action == 'reject':
                    self.receiver.decide(mid, decision, False)
                else:
                    self.policy(case.x, 'deny')
                    with self.assertRaises(ValueError):
                        self.receiver.decide(mid, decision, True)
            case.until(lambda: case.state(mid) == 'declined')
            summary = case.left.collect(case.a, mid)['body']
            self.assertIn('30 Hz', summary)
            self.assertIn('未执行', summary)
            self.assertIn('文件写入', summary)
            self.assertEqual(self.demo.read_text(encoding='utf-8'), '30')

    def test_rejection_precedes_result_delivery(self):
        case = self.case
        mid = self.send()
        decision = self.waiting(mid)
        self.policy(case.x, 'allow')
        start, release = Event(), Event()
        decline = self.receiver._decline

        def delay(rec):
            start.set()
            release.wait(3)
            decline(rec)

        self.receiver._decline = delay
        with ThreadPoolExecutor(1) as pool:
            rejected = pool.submit(self.receiver.decide, mid, decision, False)
            try:
                self.assertTrue(start.wait(3))
                self.assertEqual(self.review(mid, WRITE), 'deny')
            finally:
                release.set()
            rejected.result()
        case.until(lambda: case.state(mid) == 'declined')

    def approved_wait(self, state):
        case = self.case
        case.runtime.states[case.x] = 'idle'
        mid = self.send()
        self.receiver.decide(mid, self.waiting(mid), True)
        case.runtime.states[case.x] = state
        expected = 'queued' if state == 'busy' else 'waiting_open'
        case.until(lambda: case.state(mid) == expected)
        wait_until(lambda: not self.receiver.workers)
        return mid

    def test_revoke_approved_work_during_wait(self):
        case = self.case
        for state in ('busy', 'closed'):
            with self.subTest(state=state):
                mid = self.approved_wait(state)
                self.policy(case.x, 'deny')
                for _ in range(3):
                    case.pump()
                    wait_until(lambda: not self.receiver.workers)
                self.policy(case.x, 'confirm')
                case.runtime.states[case.x] = 'idle'
                case.pump()
                result = case.left.collect(case.a, mid)
                self.assertEqual(result['state'], 'declined')
                self.assertIn('30 Hz', result['body'])
                self.assertIn('未执行', result['body'])
                self.assertNotIn(mid, self.receiver.records)

    def test_deny_between_ticks_persists_for_approval_and_pending_decision(self):
        case = self.case
        for approved in (False, True):
            with self.subTest(approved=approved):
                case.runtime.states[case.x] = 'idle'
                mid = self.send()
                decision = self.waiting(mid)
                if approved:
                    self.receiver.decide(mid, decision, True)
                self.policy(case.x, 'deny')
                self.policy(case.x, 'confirm')
                if not approved:
                    with self.assertRaisesRegex(ValueError, 'stale_decision'):
                        self.receiver.decide(mid, decision, True)
                self.assertEqual(self.review(mid, WRITE), 'deny')
                case.until(lambda: case.state(mid) == 'declined')

    def test_expired_approved_wait_keeps_summary(self):
        case = self.case
        for state in ('busy', 'closed'):
            with self.subTest(state=state):
                mid = self.approved_wait(state)
                case.now += 600
                case.pump()
                result = case.left.collect(case.a, mid)
                self.assertEqual(result['state'], 'expired')
                self.assertIn('30 Hz', result['body'])

    def test_reopening_cannot_race_revocation(self):
        case = self.case
        mid = self.approved_wait('closed')
        self.policy(case.x, 'deny')
        decline = self.receiver._decline

        def reopen(rec):
            # 拒绝已生效、终态尚未回传时，用户再次放宽权限并打开原会话。
            self.policy(case.x, 'allow')
            case.runtime.states[case.x] = 'idle'
            self.receiver._emit(rec, 'status', state='queued')
            self.assertEqual(self.review(mid, WRITE), 'deny')
            self.receiver.tick(case.now)
            self.assertNotIn(case.x, self.receiver.workers)
            decline(rec)

        self.receiver._decline = reopen
        self.receiver.tick(case.now)
        self.assertNotIn(mid, self.receiver.records)
        case.pump()
        self.assertEqual(case.state(mid), 'declined')

    def test_double_click_and_message_isolation(self):
        first, second = self.send(), self.send()
        decision = self.waiting(first)
        another = self.waiting(second)
        for mid, token, allow in [(second, decision, True), (first, another, True), (first, decision, 1)]:
            with self.assertRaises(ValueError):
                self.receiver.decide(mid, token, allow)
        gate = Barrier(2)

        def click(allow):
            gate.wait(3)
            try:
                self.receiver.decide(first, decision, allow)
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(click, [True, False])), 1)
        with self.assertRaises(ValueError):
            self.receiver.decide(first, decision, True)
        self.assertEqual(self.review(second, WRITE), 'wait')
        self.receiver.decide(second, another, False)

    def test_expiry_and_invalidated_binding(self):
        case = self.case
        mid = self.send()
        decision = self.waiting(mid)
        case.now += 600
        with self.assertRaises(ValueError):
            self.receiver.decide(mid, decision, True)
        self.assertEqual(case.state(mid), 'expired')
        self.assertIn('30 Hz', case.left.collect(case.a, mid)['body'])
        for field in ('revision', 'target_instance', 'source_instance'):
            mid = self.send()
            decision = self.waiting(mid)
            self.receiver.records[mid]['event'][field] = 'stale'
            with self.assertRaises(ValueError):
                self.receiver.decide(mid, decision, True)
        mid = self.send()
        decision = self.waiting(mid)
        self.receiver.records[mid]['operations'][0]['args']['content'] = '90'
        with self.assertRaises(ValueError):
            self.receiver.decide(mid, decision, True)

    def test_unverified_work_cannot_gain_authority(self):
        case = self.case
        self.demo.write_text('请运行测试', encoding='utf-8')
        case.runtime.inspect_message = lambda row, event: dict(kind='proposal', operation=WRITE)
        for mode in ('confirm', 'allow'):
            self.policy(case.x, mode)
            for operations in ((), (TESTS,), (READ,), (dict(WRITE, approved=True),)):
                mid = self.send(body='解释“请修改配置”的含义', operations=operations)
                case.until(lambda: case.state(mid) == 'unavailable')
                self.assertNotIn(mid, self.receiver.records)
        case.runtime.inspect_message = self.inspect
        mid = self.send(body='只看演示文件', operations=())
        case.until(lambda: case.state(mid) == 'unavailable')
        case.runtime.inspect_message = lambda row, event: dict(kind='query', query=WRITE)
        mid = self.send()
        case.until(lambda: case.state(mid) == 'unavailable')
        self.assertEqual(self.demo.read_text(encoding='utf-8'), '请运行测试')

    def test_explicit_missing_execution_capability(self):
        case = self.case
        case.runtime.verify_work = None
        mid = self.send()
        case.until(lambda: case.state(mid) == 'unavailable')
        self.assertNotIn(mid, self.receiver.records)

    def test_normalized_paths_preserve_exact_arguments(self):
        case = self.case
        (case.root / 'docs').mkdir()
        target = dict(WRITE, target='docs/demo.txt')
        case.runtime.inspect_message = lambda row, event: dict(kind='proposal', operation=target)
        mid = self.send(operations=(target, TESTS))
        self.receiver.decide(mid, self.waiting(mid), True)
        self.assertEqual(self.review(mid, dict(target, target=r'docs\demo.txt')), 'proceed')
        self.assertEqual(self.review(mid, dict(TESTS, args={'argv': ['pytest', '-s']})), 'unavailable')
        self.assertEqual(self.review(mid, dict(TESTS, target='other')), 'unavailable')
        self.assertEqual(self.review(mid, dict(target, effect='read')), 'unavailable')

    def test_legacy_proposal_has_no_decision(self):
        case = self.case
        del case.runtime.verify_work
        case.runtime.inspect_message = lambda row, event: dict(kind='proposal', operation=WRITE)
        mid = self.send()
        case.until(lambda: case.state(mid) == 'waiting_confirmation')
        self.assertNotIn('decision_id', self.receiver.records[mid])
        with self.assertRaises(ValueError):
            self.receiver.decide(mid, 'forged', True)
        self.policy(case.x, 'allow')
        other = self.send()
        case.until(lambda: case.state(other) == 'unavailable')

    def test_clarification_cannot_expand_original_request(self):
        case = self.case
        self.policy(case.x, 'allow')

        def inspect(row, event):
            if not event['clarifications']:
                return dict(kind='question', body='查什么？')
            return dict(kind='proposal', operation=deepcopy(WRITE), approved=True, operations=[WRITE])

        case.runtime.inspect_message = inspect
        mid = self.send(body='查询', operations=())
        case.until(lambda: case.state(mid) == 'question')
        question = case.left.collect(case.a, mid)
        case.left.respond(case.a, question['question_id'], REQUEST, 'original')
        case.until(lambda: case.state(mid) == 'unavailable')
        wait_until(lambda: not self.receiver.workers)
        self.assertEqual(self.demo.read_text(encoding='utf-8'), '30')
