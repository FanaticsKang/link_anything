"""临时项目使用合成原端。只在真实协作层准入后才修改测试文件。"""
from concurrent.futures import ThreadPoolExecutor
import sqlite3
from threading import Barrier
import unittest

from link import collaboration_guard, device_pairs
from link.collaboration import Collaboration
from tests import test_collaboration_policy as policy
from tests.test_desktop_consultation import wait_until


class CollaborationExecutionTest(unittest.TestCase):
    def setUp(self):
        fixture = self.fixture = policy.CollaborationPolicyTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.case = fixture.case
        self.service = self.case.right
        self.monitor = self.case.monitor
        self.demo = fixture.demo
        self.submitted, self.writes, self.checks = [], [], []
        self.case.runtime.check_condition = self.condition
        self.case.runtime.execute = self.execute
        self.case.second.check = self.check

    def condition(self, row, original, operation):
        if operation == policy.TESTS:
            return 'proceed'
        if operation != policy.WRITE or original['body'] != policy.REQUEST:
            return 'unknown'
        result = collaboration_guard.read_local(row, policy.READ)
        if result['state'] != 'ok' or result.get('truncated'):
            return 'unknown'
        return 'satisfied' if int(result['text']) >= 60 else 'proceed'

    def check(self, event, *, start=False):
        self.checks.append(start)
        if start:
            # 必须在占用事务提交后才能让 Center 登记开始。
            with self.monitor.lock:
                self.assertFalse(self.monitor.db.in_transaction)
                self.assertEqual(self.task(event['message_id'])['state'], 'reserved')
        return self.case.second.valid

    def task(self, mid):
        return self.monitor.db.execute('SELECT * FROM device_tasks WHERE message_id=?', (mid,)).fetchone()

    def call(self, event, operation=policy.WRITE, call_id='first'):
        return dict(operation, task_id=event['task_id'], native_turn='native', call_id=call_id)

    def execute(self, row, event, before_tool):
        self.submitted.append(event)
        if before_tool(event['message_id'], self.call(event)):
            self.demo.write_text('60', encoding='utf-8')
            self.writes.append(event['task_id'])
        return dict(task_id=event['task_id'], native_turn='native', state='completed', body='已调到 60 Hz')

    def approve(self, operations=(policy.WRITE,)):
        mid = self.fixture.send(operations=operations)
        self.service.decide(mid, self.fixture.waiting(mid), True)
        return mid

    def result(self, mid):
        self.case.until(lambda: mid not in self.service.records and not self.service.workers)
        self.case.pump()
        return self.case.left.collect(self.case.a, mid)

    def test_deny_then_confirm_between_ticks_invalidates_work(self):
        case = self.case
        case.second.error = ''
        self.service._refresh = lambda: None
        for approved in (True, False):
            with self.subTest(approved=approved):
                case.runtime.states[case.x] = 'idle'
                if approved:
                    mid = self.fixture.approved_wait('busy')
                else:
                    mid = self.fixture.send()
                    decision = self.fixture.waiting(mid)
                self.assertIsNone(self.task(mid))
                for policy_name in ('deny', 'confirm'):
                    with self.monitor.lock:
                        binding = device_pairs.bindings(self.monitor.db, case.second.scope)[case.x]
                    change = dict(key=case.x, policy=policy_name, expected=binding['card_revision'])
                    self.assertIn('card_revision', self.service.handle('device_policy', change))
                if not approved:
                    with self.assertRaisesRegex(ValueError, 'stale_decision'):
                        self.service.decide(mid, decision, True)
                case.runtime.states[case.x] = 'idle'
                self.assertEqual(self.result(mid)['state'], 'declined')
                self.assertIsNone(self.task(mid))
                self.assertFalse(self.submitted or self.writes)

    def test_changed_after_confirmation(self):
        mid = self.fixture.send()
        decision = self.fixture.waiting(mid)
        self.assertIn('30 Hz', self.case.left.collect(self.case.a, mid)['body'])
        self.demo.write_text('60', encoding='utf-8')
        self.service.decide(mid, decision, True)
        result = self.result(mid)
        writes_after_external_fix = len(self.writes)
        assert writes_after_external_fix == 0
        self.assertEqual(result['state'], 'completed')
        self.assertIn('跳过', result['body'])
        self.assertFalse(self.submitted)
        self.assertNotIn(True, self.checks)

    def test_crash_after_submit(self):
        def crash(*args):
            self.execute(*args)
            raise OSError('lost response')

        self.case.runtime.execute = crash
        mid = self.approve()
        root = next(e for e in self.case.sent if e['kind'] == 'message')
        self.case.pump()
        wait_until(lambda: not self.service.workers)
        # 只有开始通知到达，原端回复、终态回传和进程内记录都丢失。
        for event in self.case.second.events:
            if event['kind'] == 'status':
                self.case.left.receive(event)
        self.case.second.events.clear()
        self.monitor.close()
        self.monitor.start()
        wait_until(lambda: all(r['status'] == 'ready' for r in self.monitor.snapshot())
                   and len(self.monitor.snapshot()) == 4)
        reboot = Collaboration(self.monitor, self.case.second, self.case.runtime)
        reboot.receive(root)
        reboot.tick(self.case.now)
        wait_until(lambda: not reboot.workers)
        sender = Collaboration(self.monitor, self.case.first, self.case.runtime)
        result = sender.collect(self.case.a, mid)
        native_submissions = len(self.submitted)
        after_restart = result['state']
        assert native_submissions == 1
        assert after_restart == "unknown"
        self.assertIn('原应用', result['body'])
        self.assertEqual(len(self.writes), 1)
        with self.monitor.lock:
            task = self.task(mid)
            self.assertEqual(task['native_turn'], 'native')
            self.assertEqual(task['state'], 'unknown')
            self.assertFalse(device_pairs.reserve(self.monitor.db, self.case.second.scope, root))

    def test_once_even_after_history_trim(self):
        mid = self.approve()
        root = next(e for e in self.case.sent if e['kind'] == 'message')
        self.service.receive(root)
        result = self.result(mid)
        self.assertEqual(result['state'], 'completed')
        self.assertEqual([e.get('state') for e in self.case.sent if e['kind'] != 'received'],
                         [None, 'waiting_confirmation', 'running', 'completed'])
        self.assertEqual(len(self.submitted), 1)
        self.assertEqual(self.writes, [self.submitted[0]['task_id']])
        self.assertEqual(self.demo.read_text(encoding='utf-8'), '60')
        self.assertEqual(self.checks.count(True), 1)
        self.assertFalse(any('task_id' in e or 'native' in str(e) for e in self.case.sent))
        with self.monitor.lock, self.monitor.db as db:
            scope = self.case.second.scope
            for number in range(201):
                uid = str(number)
                self.assertTrue(device_pairs.record(db, scope, dict(root, event_id=uid, message_id=uid)))
            self.assertFalse(db.execute('SELECT 1 FROM device_messages WHERE message_id=? AND agent_id=?',
                                        (mid, root['target']['agent_id'])).fetchone())
            task = dict(self.task(mid))
            for key in ('revision', 'source_instance', 'target_instance'):
                self.assertEqual(task[key], root[key])
            self.assertEqual(task['state'], 'completed')
            self.assertNotIn(policy.REQUEST, str(task))
            self.assertNotIn('demo.txt', str(task))
            self.assertFalse(device_pairs.reserve(db, scope, root))
        self.service.receive(root)
        self.case.pump()
        self.assertNotIn(mid, self.service.records)
        self.assertEqual(len(self.submitted), 1)

    def test_change_at_tool_and_result_loss(self):
        def changed(*args):
            self.demo.write_text('75', encoding='utf-8')
            return self.execute(*args)

        self.case.runtime.execute = changed
        result = self.result(self.approve())
        self.assertEqual(result['state'], 'completed')
        self.assertIn('跳过', result['body'])
        self.assertEqual(self.demo.read_text(encoding='utf-8'), '75')
        self.assertEqual(len(self.submitted), 1)
        self.assertEqual(self.writes, [])
        self.demo.write_text('30', encoding='utf-8')

        def wrong_turn(*args):
            return dict(self.execute(*args), native_turn='another')

        self.case.runtime.execute = wrong_turn
        result = self.result(self.approve())
        self.assertEqual(result['state'], 'unknown')
        self.assertIn('原应用', result['body'])
        self.assertEqual(len(self.writes), 1)

    def test_exact_calls_only_and_long_task(self):
        allowed = []

        def several(row, event, before_tool):
            self.submitted.append(event)
            mid = event['message_id']
            call = self.call(event)
            self.case.now += 3600
            allowed.append(before_tool(mid, call))
            allowed.append(before_tool(mid, call))
            allowed.append(before_tool(mid, dict(call, call_id='duplicate')))
            tests = self.call(event, policy.TESTS, 'second')
            allowed.append(before_tool(mid, dict(tests, call_id='first')))
            allowed.append(before_tool(mid, dict(tests, native_turn='other')))
            allowed.append(before_tool(mid, dict(tests, task_id='other')))
            allowed.append(before_tool(mid, dict(tests, args={'argv': ['pytest', '-s']})))
            allowed.append(before_tool(mid, tests))
            return dict(task_id=event['task_id'], native_turn='native', state='completed', body='两步完成')

        self.case.runtime.execute = several
        mid = self.approve((policy.WRITE, policy.TESTS))
        result = self.result(mid)
        self.assertEqual(allowed, [True, False, False, False, False, False, False, True])
        self.assertEqual(result['state'], 'completed')
        self.assertFalse(self.service.before_tool(mid, self.call(self.submitted[0])))

    def test_tighten_before_tool(self):
        def tightened(*args):
            self.fixture.policy(self.case.x, 'deny')
            return self.execute(*args)

        self.case.runtime.execute = tightened
        result = self.result(self.approve())
        self.assertEqual(result['state'], 'declined')
        self.assertEqual(self.writes, [])
        self.assertIn('未执行', result['body'])

    def test_automatic_to_confirm_inside_native_turn(self):
        def tightened(*args):
            self.fixture.policy(self.case.x, 'confirm')
            return self.execute(*args)

        self.case.runtime.execute = tightened
        self.fixture.policy(self.case.x, 'allow')
        mid = self.fixture.send()
        self.case.until(lambda: self.service.records.get(mid, {}).get('decision_id')
                        or self.case.state(mid) == 'unavailable')
        self.assertEqual(len(self.submitted), 1)
        self.assertFalse(self.writes)
        self.service.decide(mid, self.service.records[mid]['decision_id'], True)
        self.assertEqual(self.result(mid)['state'], 'completed')
        self.assertEqual(len(self.submitted), 1)
        self.assertEqual(len(self.writes), 1)

    def test_disconnect_during_tool_or_before_result(self):
        def lost(row, event, before_tool):
            self.case.second.valid = False
            return self.execute(row, event, before_tool)

        self.case.runtime.execute = lost
        mid = self.approve()
        self.result(mid)
        self.assertEqual(len(self.submitted), 1)
        self.assertEqual(self.writes, [])
        self.assertFalse(any(e['kind'] == 'result' for e in self.case.sent))
        with self.monitor.lock:
            self.assertEqual(self.task(mid)['state'], 'unknown')
        self.case.second.valid = True

        def disconnect(*args):
            result = self.execute(*args)
            self.case.second.generation += 1
            return result

        self.case.runtime.execute = disconnect
        self.result(self.approve())
        self.assertEqual(len(self.writes), 1)
        self.assertFalse(any(e['kind'] == 'result' for e in self.case.sent))

    def test_storage_and_start_fail_closed(self):
        mid = self.approve()
        with self.monitor.lock, self.monitor.db as db:
            db.execute("""CREATE TEMP TRIGGER refuse BEFORE INSERT ON device_tasks BEGIN
                       SELECT RAISE(ABORT, 'storage'); END""")
        self.assertEqual(self.result(mid)['state'], 'unavailable')
        self.assertNotIn(True, self.checks)
        with self.monitor.lock, self.monitor.db as db:
            db.execute('DROP TRIGGER refuse')
        self.case.second.check = lambda event, *, start=False: self.check(event, start=start) and not start
        mid = self.approve()
        self.result(mid)
        self.assertEqual(self.checks.count(True), 1)
        self.assertFalse(self.submitted)
        for _ in range(2):
            self.case.pump()
        self.assertNotIn(mid, self.service.records)
        self.assertFalse(self.submitted)

    def test_unavailable_condition_or_no_actual_call(self):
        del self.case.runtime.check_condition
        self.assertEqual(self.result(self.approve())['state'], 'unavailable')
        self.assertFalse(self.submitted)
        self.case.runtime.check_condition = self.condition
        for state, expected in [('declined', 'declined'), ('completed', 'unknown')]:
            self.case.runtime.execute = lambda row, event, before_tool: dict(
                task_id=event['task_id'], native_turn='native', state=state, body='原端摘要')
            self.assertEqual(self.result(self.approve())['state'], expected)
        self.assertFalse(self.writes)

    def test_only_original_envelope_can_reserve(self):
        mid = self.fixture.send()
        root, = self.case.first.events
        self.service.receive(root)
        with self.monitor.lock, self.monitor.db as db:
            scope = self.case.second.scope
            for key in ('revision', 'turn_id', 'target_instance', 'source_instance', 'body'):
                self.assertFalse(device_pairs.reserve(db, scope, dict(root, **{key: 'stale'})), key)
            self.assertTrue(device_pairs.reserve(db, scope, root))
            for count in range(201):
                uid = str(count)
                device_pairs.record(db, scope, dict(root, event_id=uid, message_id=uid))
            self.assertFalse(device_pairs.reserve(db, scope, root))
        self.monitor.close()
        self.monitor.start()
        with self.monitor.lock:
            self.assertEqual(self.task(mid)['state'], 'unknown')

    def test_transient_failure_cannot_restart_execution(self):
        attempts = []

        def retry(row, event, before_tool):
            mid = event['message_id']
            if fault == 'check':
                self.case.second.valid = False
            else:
                with self.monitor.lock, self.monitor.db as db:
                    db.execute("""CREATE TEMP TRIGGER refuse BEFORE INSERT ON device_calls BEGIN
                               SELECT RAISE(ABORT, 'storage'); END""")
            attempts.append(before_tool(mid, self.call(event)))
            self.case.second.valid = True
            with self.monitor.lock, self.monitor.db as db:
                db.execute('DROP TRIGGER IF EXISTS refuse')
            attempts.append(before_tool(mid, self.call(event, call_id='retry')))
            return dict(task_id=event['task_id'], native_turn='native', state='completed', body='无效')

        self.case.runtime.execute = retry
        for fault in ('check', 'storage'):
            with self.subTest(fault=fault):
                attempts.clear()
                mid = self.approve()
                self.result(mid)
                self.assertEqual(attempts, [False, False])
                with self.monitor.lock:
                    self.assertEqual(self.task(mid)['state'], 'unknown')
                if fault == 'check':
                    self.assertFalse(any(e['kind'] == 'result' and e['message_id'] == mid for e in self.case.sent))

    def test_revocation_during_start_and_expiry_before_submit(self):
        def revoke(event, *, start=False):
            accepted = self.check(event, start=start)
            if start:
                self.fixture.policy(self.case.x, 'deny')
            return accepted

        self.case.second.check = revoke
        result = self.result(self.approve())
        self.assertEqual(result['state'], 'declined')
        self.assertFalse(self.submitted)
        self.fixture.policy(self.case.x, 'confirm')

        def delay(event, *, start=False):
            accepted = self.check(event, start=start)
            if start:
                self.case.now += 600
            return accepted

        self.case.second.check = delay
        self.assertEqual(self.result(self.approve())['state'], 'expired')
        self.assertFalse(self.submitted)

    def test_retry_of_pending_result_requires_live_center(self):
        request = self.case.second.request
        pending = []

        def full(path, data):
            if data['event']['kind'] == 'result':
                pending.append(data['event'])
                raise ValueError('busy')
            return request(path, data)

        self.case.second.request = full
        mid = self.approve()
        self.case.pump()
        wait_until(lambda: not self.service.workers)
        self.assertEqual(len(pending), 1)
        self.case.second.request = request
        self.case.second.valid = False
        self.case.pump()
        self.case.second.valid = True
        self.case.pump()
        self.case.pump()
        self.assertNotEqual(self.case.state(mid), 'completed')
        self.assertFalse(any(e['kind'] == 'result' for e in self.case.sent))

    def test_concurrent_and_repeated_approved_steps(self):
        attempts = []

        def concurrent(row, event, before_tool):
            mid = event['message_id']
            gate = Barrier(2)

            def same_call(_):
                gate.wait(3)
                return before_tool(mid, self.call(event))

            with ThreadPoolExecutor(2) as pool:
                attempts.extend(sorted(pool.map(same_call, range(2))))
            attempts.append(before_tool(mid, self.call(event, call_id='second')))
            attempts.append(before_tool(mid, self.call(event, call_id='third')))
            return dict(task_id=event['task_id'], native_turn='native', state='completed', body='两步完成')

        self.case.runtime.execute = concurrent
        result = self.result(self.approve((policy.WRITE, policy.WRITE)))
        self.assertEqual(attempts, [False, True, True, False])
        self.assertEqual(result['state'], 'completed')

    def test_expanded_scope_requires_fresh_decision_on_same_turn(self):
        attempts = []

        def expanded(row, event, before_tool):
            self.submitted.append(event)
            mid = event['message_id']
            attempts.append(before_tool(mid, self.call(event)))
            self.fixture.verified[row['key'], mid].append(policy.TESTS)
            attempts.append(before_tool(mid, self.call(event, policy.TESTS, 'second')))
            return dict(task_id=event['task_id'], native_turn='native', state='completed', body='两步完成')

        self.case.runtime.execute = expanded
        mid = self.approve()
        self.case.until(lambda: self.service.records.get(mid, {}).get('decision_id') or mid not in self.service.records)
        self.assertEqual(attempts, [True])
        rec = self.service.records[mid]
        self.assertEqual(rec['operations'], [policy.WRITE, policy.TESTS])
        self.service.decide(mid, rec['decision_id'], True)
        self.assertEqual(self.result(mid)['state'], 'completed')
        self.assertEqual(attempts, [True, True])
        self.assertEqual(len(self.submitted), 1)

    def test_lost_native_stream_finishes_as_unknown(self):
        def disconnected(*args):
            self.execute(*args)
            raise EOFError('stream closed')

        self.case.runtime.execute = disconnected
        mid = self.approve()
        self.case.pump()
        wait_until(lambda: not self.service.workers)
        self.case.pump()
        self.assertEqual(self.case.state(mid), 'unknown')
        self.assertEqual(len(self.submitted), 1)
        self.assertEqual(len(self.writes), 1)

    def test_database_read_failure_at_tool_boundary(self):
        attempts = []

        def unavailable(row, event, before_tool):
            mid = event['message_id']
            with self.monitor.lock:
                self.monitor.db.set_authorizer(lambda op, *_: sqlite3.SQLITE_DENY if op == sqlite3.SQLITE_READ
                                               else sqlite3.SQLITE_OK)
            try:
                attempts.append(before_tool(mid, self.call(event)))
            finally:
                with self.monitor.lock:
                    self.monitor.db.set_authorizer(None)
            attempts.append(before_tool(mid, self.call(event)))
            return dict(task_id=event['task_id'], native_turn='native', state='completed', body='无效')

        self.case.runtime.execute = unavailable
        mid = self.approve()
        self.case.pump()
        wait_until(lambda: not self.service.workers)
        result = self.result(mid)
        self.assertEqual(attempts, [False, False])
        self.assertEqual(result['state'], 'unknown')

    def test_missing_or_uncertain_reservation_after_center_start(self):
        def uncertain(event, *, start=False):
            accepted = self.check(event, start=start)
            if start:
                with self.monitor.lock, self.monitor.db as db:
                    db.execute(change, (event['message_id'],))
            return accepted

        self.case.second.check = uncertain
        for change in ("UPDATE device_tasks SET state='unknown' WHERE message_id=?",
                       "DELETE FROM device_tasks WHERE message_id=?"):
            with self.subTest(change=change):
                self.demo.write_text('30', encoding='utf-8')
                result = self.result(self.approve())
                self.assertEqual(result['state'], 'unknown')
                self.assertFalse(self.submitted)
                self.assertFalse(self.writes)

    def test_running_needs_start_evidence(self):
        seen = []
        request = self.case.second.request

        def observe(path, data):
            if data['event'].get('state') == 'running':
                seen.append('running')
            return request(path, data)

        def reject(row, event, before_tool):
            seen.append('refused')
            return dict(task_id=event['task_id'], native_turn='native', state='declined', body='原端拒绝')

        def accept(*args):
            seen.append('accepted')
            return self.execute(*args)

        self.case.second.request = observe
        self.case.runtime.execute = reject
        self.assertEqual(self.result(self.approve())['state'], 'declined')
        self.case.runtime.execute = accept
        self.assertEqual(self.result(self.approve())['state'], 'completed')
        self.assertEqual(seen, ['refused', 'accepted', 'running'])

    def test_busy_after_last_confirmation_blocks_delivery(self):
        # 在最后一次本机复核时收紧原先的自动批准。
        started = False

        def check(event, *, start=False):
            nonlocal started
            if start:
                started = True
            return self.check(event, start=start)

        def condition(*args):
            if started and self.case.runtime.states.get(self.case.x) != 'busy':
                self.fixture.policy(self.case.x, 'confirm')
            return self.condition(*args)

        self.case.second.check = check
        self.case.runtime.check_condition = condition
        self.fixture.policy(self.case.x, 'allow')
        mid = self.fixture.send()
        decision = self.fixture.waiting(mid)
        self.case.runtime.states[self.case.x] = 'busy'
        self.service.decide(mid, decision, True)
        self.case.until(lambda: self.case.state(mid) == 'queued')
        self.assertFalse(self.submitted)
        self.assertFalse(self.writes)
        self.assertFalse(any(e.get('state') == 'running' for e in self.case.sent))

    def test_became_busy_during_final_condition_check(self):
        after_start = False

        def check(event, *, start=False):
            nonlocal after_start
            after_start |= start
            return self.check(event, start=start)

        def condition(*args):
            if after_start:
                self.case.runtime.states[self.case.x] = 'busy'
            return self.condition(*args)

        self.case.second.check = check
        self.case.runtime.check_condition = condition
        mid = self.approve()
        self.case.pump()
        wait_until(lambda: not self.service.workers)
        self.case.pump()
        self.assertEqual(self.case.state(mid), 'queued')
        self.assertFalse(self.submitted)
        self.assertFalse(self.writes)

    def test_revoke_after_native_write_suppresses_result(self):
        def revoke(*args):
            result = self.execute(*args)
            self.fixture.policy(self.case.x, 'deny')
            return dict(result, body='禁止返回的原端结果')

        self.case.runtime.execute = revoke
        mid = self.approve()
        self.result(mid)
        self.assertEqual(len(self.writes), 1)
        self.assertFalse(any(e['kind'] == 'result' for e in self.case.sent))
        self.assertNotIn('禁止返回的原端结果', str(self.case.sent))

    def test_revoke_blocks_retry_of_running_and_result(self):
        request = self.case.second.request
        for delayed in ('running', 'completed'):
            with self.subTest(delayed=delayed):
                self.fixture.policy(self.case.x, 'confirm')
                self.demo.write_text('30', encoding='utf-8')

                def full(path, data):
                    if data['event'].get('state') == delayed:
                        raise ValueError('busy')
                    return request(path, data)

                self.case.second.request = full
                mid = self.approve()
                self.case.pump()
                wait_until(lambda: not self.service.workers)
                self.assertEqual(self.demo.read_text(encoding='utf-8'), '60')
                self.case.second.events.clear()
                self.fixture.policy(self.case.x, 'deny')
                self.fixture.policy(self.case.x, 'allow')
                self.case.second.request = request
                for _ in range(3):
                    self.service.tick(self.case.now)
                self.assertFalse(any(e['message_id'] == mid for e in self.case.second.events))

    def test_satisfied_write_does_not_skip_requested_tests(self):
        allowed = []

        def steps(row, event, before_tool):
            self.submitted.append(event)
            allowed.append(before_tool(event['message_id'], self.call(event)))
            allowed.append(before_tool(event['message_id'], self.call(event, policy.TESTS, 'second')))
            return dict(task_id=event['task_id'], native_turn='native', state='completed', body='运行测试完成')

        self.case.runtime.execute = steps
        mid = self.approve((policy.WRITE, policy.TESTS))
        self.demo.write_text('60', encoding='utf-8')
        result = self.result(mid)
        self.assertEqual(allowed, [False, True])
        self.assertEqual(len(self.submitted), 1)
        self.assertEqual(result['state'], 'completed')
        self.assertIn('测试', result['body'])

    def test_rejected_scope_change_cannot_shorten_completion(self):
        allowed = []

        def shrink(row, event, before_tool):
            mid = event['message_id']
            allowed.append(before_tool(mid, self.call(event)))
            self.fixture.verified[row['key'], mid] = [policy.TESTS]
            allowed.append(before_tool(mid, self.call(event, policy.TESTS, 'second')))
            return dict(task_id=event['task_id'], native_turn='native', state='completed', body='只执行了第一步')

        self.case.runtime.execute = shrink
        self.fixture.policy(self.case.x, 'allow')
        mid = self.fixture.send(operations=(policy.WRITE, policy.TESTS))
        result = self.result(mid)
        self.assertEqual(allowed, [True, False])
        self.assertEqual(result['state'], 'unknown')
        self.assertNotIn('只执行了第一步', result['body'])

    def test_late_native_refusal_is_not_a_local_decline(self):
        emit = self.service._emit

        def revoke(rec, kind, body='', **fields):
            if kind == 'result':
                self.fixture.policy(self.case.x, 'deny')
            emit(rec, kind, body, **fields)

        self.service._emit = revoke
        self.case.runtime.execute = lambda row, event, before_tool: dict(
            task_id=event['task_id'], native_turn='native', state='declined', body='原端拒绝详情')
        self.result(self.approve())
        self.assertFalse(any(e['kind'] == 'result' for e in self.case.sent))

    def test_revoke_after_running_before_next_native_step(self):
        attempts = []

        def partial(row, event, before_tool):
            mid = event['message_id']
            attempts.append(before_tool(mid, self.call(event)))
            self.fixture.policy(self.case.x, 'deny')
            self.fixture.policy(self.case.x, 'allow')
            attempts.append(before_tool(mid, self.call(event, policy.TESTS, 'second')))
            return dict(task_id=event['task_id'], native_turn='native', state='completed', body='部分结果')

        self.case.runtime.execute = partial
        self.result(self.approve((policy.WRITE, policy.TESTS)))
        self.assertEqual(attempts, [True, False])
        self.assertFalse(any(e['kind'] == 'result' for e in self.case.sent))

    def test_native_skips_only_still_satisfied_prefix(self):
        attempts = []

        def direct_tests(row, event, before_tool):
            self.demo.write_text(current, encoding='utf-8')
            attempts.append(before_tool(event['message_id'], self.call(event, policy.TESTS, 'tests')))
            return dict(task_id=event['task_id'], native_turn='native', state='completed', body='测试完成')

        self.case.runtime.execute = direct_tests
        for current, expected in [('60', 'completed'), ('30', 'unknown')]:
            self.demo.write_text('30', encoding='utf-8')
            mid = self.approve((policy.WRITE, policy.TESTS))
            self.demo.write_text('60', encoding='utf-8')
            self.assertEqual(self.result(mid)['state'], expected)
        self.assertEqual(attempts, [True, False])

    def test_retry_terminal_after_sqlite_recheck_failure(self):
        for revoke in (False, True):
            with self.subTest(revoke=revoke):
                self.demo.write_text('30', encoding='utf-8')
                self.fixture.policy(self.case.x, 'confirm')
                mid = self.approve()
                withdrawn = self.service._withdrawn
                blocked = []

                def unavailable(rec):
                    if rec.get('posting') and mid not in self.service.records and not blocked:
                        blocked.append(mid)
                        raise sqlite3.OperationalError('busy database')
                    return withdrawn(rec)

                self.service._withdrawn = unavailable
                self.case.pump()
                wait_until(lambda: not self.service.workers)
                self.service._withdrawn = withdrawn
                self.assertEqual(blocked, [mid])
                self.assertFalse(any(e['kind'] == 'result' for e in self.case.second.events))
                with self.monitor.lock:
                    event_id, = self.monitor.db.execute("""SELECT event_id FROM device_messages
                        WHERE message_id=? AND kind='result' AND incoming=0""", (mid,)).fetchone()
                if revoke:
                    self.fixture.policy(self.case.x, 'deny')
                for _ in range(6):
                    self.case.pump()
                returned = [e['event_id'] for e in self.case.sent if e['kind'] == 'result' and e['message_id'] == mid]
                self.assertEqual(returned, [] if revoke else [event_id])
                self.assertNotIn(mid, list(self.service._pending))
                self.assertEqual(self.case.state(mid), 'running' if revoke else 'completed')
                self.assertEqual(sum(e['message_id'] == mid for e in self.submitted), 1)
                self.assertEqual(len(self.writes), 2 if revoke else 1)

    def test_sqlite_failure_before_and_after_terminal_request(self):
        mid = self.approve()
        request = self.case.second.request
        attempts = []

        def uncertain(path, data):
            if data['event']['kind'] == 'result':
                attempts.append(data['event']['event_id'])
                if len(attempts) == 1:
                    raise ValueError('busy')
                raise sqlite3.OperationalError('unknown delivery')
            return request(path, data)

        self.case.second.request = uncertain
        self.case.pump()
        wait_until(lambda: not self.service.workers)
        bound = self.service._bound

        def unreadable(rec):
            raise sqlite3.OperationalError('busy database')

        self.service._bound = unreadable
        try:
            self.service.tick(self.case.now)
        finally:
            self.service._bound = bound
        self.assertEqual(len(attempts), 1)
        for _ in range(6):
            self.case.pump()
        self.assertEqual(attempts, [attempts[0], attempts[0]])
        self.assertNotIn(mid, list(self.service._pending))
        self.assertEqual(len(self.submitted), 1)
        self.assertEqual(len(self.writes), 1)
