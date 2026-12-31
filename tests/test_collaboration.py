"""使用两套作用域、真实监控和配对表，替代网络与尚未接入的原生推理。"""
from copy import deepcopy
from threading import Event
from unittest.mock import patch

from link import device_pairs
from link.collaboration import Collaboration
from link.desktop_monitor import DesktopMonitor
from tests.test_desktop_consultation import wait_until
from tests.test_local_pairs import PairFiles


class Link:
    def __init__(self, device, peer):
        self.scope = ('https://center.test', 'test', device)
        self.online = True
        self.instance_id = 'instance-' + device
        self.devices = [dict(device_id=peer, name=peer, online=True, instance_id='instance-' + peer)]
        self.generation = 1
        self.events = []
        self.valid = True

    def request(self, path, data):
        assert path == 'send' and data.keys() == {'event'}
        event = deepcopy(data['event'])
        self.events.append(event)
        return dict(event_id=event['event_id'])

    def check(self, event, *, start=False):
        assert not start
        return self.valid


class Runtime:
    def __init__(self):
        self.states = {}
        self.turns = {}
        self.calls = []

    def state(self, row):
        return self.states.get(row['key'], 'idle')

    def turn_active(self, row, turn_id):
        return self.turns.get(row['key'], 'original') == turn_id

    def inspect_message(self, row, event):
        self.calls.append((row['key'], event))
        if event['body'] == '时间单位？' and not event.get('clarifications'):
            return dict(kind='question', body='采集还是接收？')
        if event['body'] == '修改配置':
            return dict(kind='proposal', body='已查到 30 Hz', operation=dict(
                tool='write_file', target='demo.txt', args={'content': '60'}, effect='write'))
        return dict(kind='answer', body='微秒')


class CollaborationTest(PairFiles):
    def setUp(self):
        self.enterContext(patch.object(DesktopMonitor, 'device_enabled', True))
        super().setUp()
        self.now = 1000.0
        self.enterContext(patch('link.collaboration.time', side_effect=lambda: self.now))
        self.first, self.second = Link('one', 'two'), Link('two', 'one')
        self.runtime = Runtime()
        self.left = Collaboration(self.monitor, self.first, self.runtime)
        self.right = Collaboration(self.monitor, self.second, self.runtime)
        with self.monitor.lock, self.monitor.db as db:
            def endpoint(link, key):
                card, = device_pairs.cards(db, link.scope, {key: self.monitor.rows[key]})
                return dict(device_id=link.scope[2], agent_id=card['agent_id'])

            a, b = endpoint(self.first, self.a), endpoint(self.first, self.b)
            x, y = endpoint(self.second, self.x), endpoint(self.second, self.y)
            pairs = [dict(pair_id=p, revision='rev-' + p, left=l, right=r)
                     for p, l, r in [('ax', a, x), ('bx', b, x), ('ay', a, y), ('by', b, y)]]
            for link in (self.first, self.second):
                device_pairs.sync(db, link.scope, pairs)
        self.sent = []
        self.addCleanup(self.finish)

    def finish(self):
        self.first.online = self.second.online = False
        self.left.tick(self.now)
        self.right.tick(self.now)
        wait_until(lambda: not self.left.workers and not self.right.workers)

    def pump(self):
        for link, target in [(self.first, self.right), (self.second, self.left)]:
            while link.events:
                event = link.events.pop(0)
                self.sent.append(event)
                target.receive(event)
        for service in (self.left, self.right):
            service.tick(self.now)

    def until(self, check):
        def test():
            self.pump()
            return check()
        return wait_until(test)

    def state(self, mid, key=None):
        return self.left.collect(key or self.a, mid)['state']

    def test_question_roundtrip_and_reverse(self):
        first_sent = self.now
        mid = self.left.send(self.a, 'ax', '时间单位？', 'original')
        self.assertEqual(self.state(mid), 'sent')
        self.until(lambda: self.state(mid) == 'question')
        question = self.left.collect(self.a, mid)
        self.assertEqual(question['body'], '采集还是接收？')
        self.now += 599
        for key, turn in [(self.b, 'original'), (self.a, 'later')]:
            with self.assertRaises(ValueError):
                self.left.respond(key, question['question_id'], '采集', turn)
        self.left.respond(self.a, question['question_id'], '采集', 'original')
        with self.assertRaises(ValueError):
            self.left.respond(self.a, question['question_id'], '接收', 'original')
        self.until(lambda: self.state(mid) == 'completed')
        self.assertEqual(self.left.collect(self.a, mid)['body'], '微秒')
        self.assertEqual(self.runtime.calls[-1][1]['clarifications'],
                         [dict(question='采集还是接收？', supplement='采集')])
        root_ids = {e['message_id'] for e in self.sent}
        assert len(root_ids) == 1
        deadline, = {e['expires_at'] for e in self.sent}
        assert deadline == first_sent + 600
        turn, = {e['turn_id'] for e in self.sent}
        self.assertNotEqual(turn, 'original')
        self.assertEqual([e['kind'] for e in self.sent if e['kind'] != 'status'],
                         ['message', 'received', 'question', 'supplement', 'result'])
        back = self.right.send(self.x, 'ax', '反向提问', 'original')
        self.until(lambda: self.right.collect(self.x, back)['state'] == 'completed')
        self.assertEqual(self.runtime.calls[-1][0], self.a)

    def test_different_local_clocks_keep_original_center_deadline(self):
        # 发端快 900 秒，收端慢 900 秒。网络重试和补充都不得重算协议时间。
        self.first.server_offset = -900
        self.second.server_offset = 900
        self.now = 3000
        mid = self.left.send(self.a, 'ax', '时间单位？', 'original')
        self.assertEqual(self.left.collect(self.a, mid)['expires_at'], 3600)
        root, = self.first.events
        self.assertEqual(root['expires_at'], 2700)
        self.now = 1200
        self.right.receive(root)
        self.now += 100
        self.right.receive(root)
        self.right._emit(self.right.records[mid], 'question', '请补充', ref=mid)
        self.now = 3599
        for event in self.second.events:
            self.left.receive(event)
        self.left.respond(self.a, self.left.collect(self.a, mid)['question_id'], '采集', 'original')
        self.now = 1799
        self.right.receive(self.first.events[-1])
        self.assertEqual(len(self.right.records[mid]['clarifications']), 1)
        self.assertEqual({e['expires_at'] for e in self.first.events + self.second.events}, {2700})
        self.now = 1800
        self.right.tick(self.now)
        self.assertNotIn(mid, self.right.records)
        self.now = 3600
        self.assertEqual(self.state(mid), 'expired')

    def test_four_way_wait_across_pairs(self):
        for key in (self.a, self.x, self.b, self.y):
            self.runtime.states[key] = 'busy'
        sends = [(self.left, self.a, 'ax'), (self.right, self.x, 'bx'),
                 (self.left, self.b, 'by'), (self.right, self.y, 'ay')]
        messages = [(service, key, service.send(key, pair, '同时发起', 'original'))
                    for service, key, pair in sends]
        for _ in range(3):
            self.pump()
            wait_until(lambda: not self.left.workers and not self.right.workers)
        self.assertIn('busy', [service.collect(key, mid)['state'] for service, key, mid in messages])
        self.assertFalse(self.runtime.calls)

    def test_queue_limits_and_cycles(self):
        mid = self.left.send(self.a, 'ax', '时间单位？', 'original')
        self.until(lambda: self.state(mid) == 'question')
        more = [self.left.send(self.b, 'bx', '继续', 'original') for _ in range(6)]
        self.until(lambda: self.state(more[-1], self.b) == 'busy')
        active = int(self.state(mid) == 'question')
        waiting = sum(self.state(m, self.b) == 'queued' for m in more)
        sixth = self.state(more[-1], self.b)
        assert (active, waiting, sixth) == (1, 5, "busy")
        self.assertEqual(len(self.runtime.calls), 1)
        forward = self.left.send(self.a, 'ay', '同时发起', 'original')
        reverse = self.right.send(self.y, 'ay', '同时发起', 'original')
        self.until(lambda: self.state(forward) == self.right.collect(self.y, reverse)['state'] == 'busy')
        self.assertEqual(len(self.runtime.calls), 1)

    def test_collect_from_later_turn(self):
        mid = self.left.send(self.a, 'ax', '充分的信息', 'original')
        self.runtime.turns[self.a] = 'later'
        self.until(lambda: self.state(mid) == 'completed')
        reboot = Collaboration(self.monitor, self.first, self.runtime)
        self.assertEqual(reboot.collect(self.a, mid)['body'], '微秒')
        for key in (self.b, self.x):
            with self.assertRaises(ValueError):
                reboot.collect(key, mid)
        with self.monitor.lock, self.monitor.db as db:
            device_pairs.disconnect(db, self.first.scope, 'ax', 'rev-ax')
        with self.assertRaises(ValueError):
            self.left.collect(self.a, mid)

    def test_missing_information_after_originating_turn_ends(self):
        mid = self.left.send(self.a, 'ax', '时间单位？', 'original')
        self.until(lambda: self.state(mid) == 'question')
        self.runtime.turns[self.a] = 'later'
        self.until(lambda: self.state(mid) == 'unavailable')
        self.assertIn('采集还是接收？', self.left.collect(self.a, mid)['body'])
        self.assertEqual(len(self.runtime.calls), 1)

    def test_receipt_replay_and_invalid_envelopes(self):
        mid = self.left.send(self.a, 'ax', '只读', 'original')
        root, = self.first.events
        for changes in (dict(turn_id=''), dict(body='额' * 2731), dict(target=root['source']),
                        dict(expires_at=self.now + 601), dict(expires_at=float('nan')),
                        dict(source_instance='old'), dict(target_instance='old'), dict(approved=True)):
            self.right.receive(dict(root, **changes))
        self.assertEqual(self.second.events, [])
        self.right.receive(root)
        self.right.receive(root)
        first, duplicate = [e for e in self.second.events if e['kind'] == 'received']
        self.assertEqual(first, duplicate)
        self.assertNotEqual(first['event_id'], mid)
        self.until(lambda: self.state(mid) == 'completed')
        self.right.receive(root)
        self.pump()
        self.assertEqual(len(self.runtime.calls), 1)
        late = dict(first, event_id='late', kind='status', state='running')
        self.left.receive(late)
        self.assertEqual(self.state(mid), 'completed')
        with self.monitor.lock:
            count = self.monitor.db.execute("SELECT count(*) FROM device_messages WHERE kind='received'").fetchone()
            self.assertEqual(count[0], 2)

    def test_correlations_and_terminal_states(self):
        mid = self.left.send(self.a, 'ax', '测试', 'original')
        root, = self.first.events
        self.right.receive(root)
        receipt = self.second.events[0]
        for changes in (dict(pair_id='ay'), dict(revision='v'), dict(expires_at=self.now + 100),
                        dict(turn_id='other'), dict(kind='question', ref='other', body='问题'),
                        dict(kind='supplement', ref=mid, body='补充'), dict(kind='result', state='queued')):
            self.left.receive(dict(receipt, **changes))
        self.assertEqual(self.state(mid), 'sent')
        self.left.receive(receipt)
        self.left.receive(dict(receipt, event_id='go', kind='status', state='running'))
        self.left.receive(dict(receipt, event_id='old', kind='status', state='queued'))
        self.now += 601
        self.left.tick(self.now)
        self.assertEqual(self.state(mid), 'running')
        self.left.receive(dict(receipt, event_id='done', kind='result', state='completed', body='已完成'))
        self.assertEqual(self.state(mid), 'completed')

    def test_busy_closed_and_user_starts_before_inspection(self):
        self.runtime.states[self.x] = 'closed'
        mid = self.left.send(self.a, 'ax', '测试', 'original')
        self.until(lambda: self.state(mid) == 'waiting_open')
        self.runtime.states[self.x] = 'idle'

        def user_started(event):
            self.runtime.states[self.x] = 'busy'
            return True

        self.second.check = user_started
        self.until(lambda: self.state(mid) == 'queued')
        self.assertEqual(self.runtime.calls, [])
        self.second.check = lambda event: True
        self.runtime.states[self.x] = 'idle'
        self.until(lambda: self.state(mid) == 'completed')
        self.assertEqual(len(self.runtime.calls), 1)

    def test_waiting_confirmation_and_deadline(self):
        mid = self.left.send(self.a, 'ax', '修改配置', 'original')
        self.until(lambda: self.state(mid) == 'waiting_confirmation')
        self.assertIn('30 Hz', self.left.collect(self.a, mid)['body'])
        other = self.left.send(self.a, 'ax', '资料', 'original')
        self.until(lambda: self.state(other) == 'completed')
        self.runtime.states[self.x] = 'busy'
        more = [self.left.send(self.a, 'ax', '排队', 'original') for _ in range(5)]
        self.until(lambda: self.state(more[-1]) == 'busy')
        self.now += 600
        self.pump()
        self.assertEqual([self.state(m) for m in [mid, *more[:-1]]], ['expired'] * 5)
        self.runtime.states[self.x] = 'idle'
        self.pump()
        self.assertEqual(len(self.runtime.calls), 2)

    def test_independent_sessions_and_revocation_during_inspection(self):
        blocked, release = Event(), Event()
        self.addCleanup(release.set)
        inspect = self.runtime.inspect_message

        def slow(row, event):
            if row['key'] == self.x:
                blocked.set()
                release.wait(4)
            return inspect(row, event)

        self.runtime.inspect_message = slow
        first = self.left.send(self.a, 'ax', '慢', 'original')
        self.pump()
        self.assertTrue(blocked.wait(2))
        other = self.left.send(self.a, 'ay', '快', 'original')
        self.until(lambda: self.state(other) == 'completed')
        with self.monitor.lock, self.monitor.db as db:
            device_pairs.disconnect(db, self.second.scope, 'ax', 'rev-ax')
        release.set()
        self.until(lambda: not self.right.workers)
        self.assertFalse(any(e['kind'] == 'result' and e['message_id'] == first for e in self.sent))
        self.first.devices[0]['instance_id'] = 'reopened'
        self.left.tick(self.now)
        self.assertEqual(self.state(first), 'interrupted')
        self.assertEqual(self.state(other), 'completed')

    def test_restart_no_work_replay_or_stale_progress(self):
        mid = self.left.send(self.a, 'ax', '修改配置', 'original')
        self.until(lambda: self.state(mid) == 'waiting_confirmation')
        reboot = Collaboration(self.monitor, self.first, self.runtime)
        self.assertEqual(reboot.collect(self.a, mid)['state'], 'interrupted')
        receiver = Collaboration(self.monitor, self.second, self.runtime)
        receiver.receive(self.sent[0])
        receiver.tick(self.now)
        self.assertEqual(len(self.runtime.calls), 1)

    def test_recheck_and_send_scope(self):
        for key, body, turn in [(self.b, '测试', 'original'), (self.a, '', 'original'),
                                (self.a, '字' * 2731, 'original'), (self.a, '测试', 'later')]:
            with self.assertRaises(ValueError):
                self.left.send(key, 'ax', body, turn)
        self.assertFalse(self.first.events)
        mid = self.left.send(self.a, 'ax', '测试', 'original')
        self.second.valid = False
        self.until(lambda: self.state(mid) == 'unavailable')
        self.assertFalse(self.runtime.calls)
        with self.monitor.lock, self.monitor.db as db:
            db.execute('DELETE FROM device_verified_projects WHERE key=?', (self.a,))
        with self.assertRaises(ValueError):
            self.left.send(self.a, 'ax', '不可投递', 'original')

    def test_late_start_notice_for_previously_reserved_work(self):
        mid = self.left.send(self.a, 'ax', '修改配置', 'original')
        self.right.receive(self.first.events[0])
        receipt = self.second.events[0]
        self.left.receive(receipt)
        self.now += 601
        # Center 只允许到期前已经占用的工作跨期限回传这两种事件。
        self.left.receive(dict(receipt, event_id='started', kind='status', state='running'))
        self.assertEqual(self.state(mid), 'running')
        reboot = Collaboration(self.monitor, self.first, self.runtime)
        self.assertEqual(reboot.collect(self.a, mid)['state'], 'unknown')
        self.left.receive(dict(receipt, event_id='completed', kind='result', state='completed', body='已完成'))
        self.assertEqual(self.state(mid), 'completed')

    def test_unverified_project_cannot_collect_or_enter_original_session(self):
        mid = self.left.send(self.a, 'ax', '查找', 'original')
        self.until(lambda: self.state(mid) == 'completed')
        with self.monitor.lock, self.monitor.db as db:
            db.execute('DELETE FROM device_verified_projects WHERE key=?', (self.a,))
        with self.assertRaises(ValueError):
            self.left.collect(self.a, mid)
        second = self.left.send(self.b, 'bx', '查找', 'original')
        marker = self.root / '.git'
        marker.write_text('gitdir: ../another/.git/worktrees/ws', encoding='utf-8')
        self.until(lambda: self.state(second, self.b) == 'unavailable')
        self.assertEqual(len(self.runtime.calls), 1)

    def test_reentrant_tick_before_receipt_and_duplicate_ack_failure(self):
        mid = self.left.send(self.a, 'ax', '测试', 'original')
        request = self.second.request

        def check_receiving(path, data):
            if data['event']['kind'] == 'received':
                self.right.tick(self.now)
                self.assertNotIn(self.x, self.right.workers)
            return request(path, data)

        self.second.request = check_receiving
        original = self.first.events.pop()
        self.right.receive(original)

        def queue_full(path, data):
            raise ValueError('busy')

        self.second.request = queue_full
        self.right.receive(original)
        self.second.request = request
        self.until(lambda: self.state(mid) == 'completed')
        self.assertEqual(len(self.runtime.calls), 1)

    def test_reject_expired_supplement_and_wrong_reference(self):
        mid = self.left.send(self.a, 'ax', '时间单位？', 'original')
        self.until(lambda: self.state(mid) == 'question')
        question_id = self.left.collect(self.a, mid)['question_id']
        self.left.respond(self.a, question_id, '采集时间', 'original')
        supplement, = self.first.events
        self.right.receive(dict(supplement, ref='foreign'))
        self.right.tick(self.now)
        self.assertNotIn(self.x, self.right.workers)
        self.now += 600
        self.pump()
        self.assertEqual(self.state(mid), 'expired')
        self.assertEqual(len(self.runtime.calls), 1)

    def test_only_retained_summary_is_collectable(self):
        mid = self.left.send(self.a, 'ax', '资料', 'original')
        self.until(lambda: self.state(mid) == 'completed')
        with self.monitor.lock, self.monitor.db as db:
            for i in range(200):
                root = dict(self.sent[0], event_id=str(i), message_id=str(i))
                self.assertTrue(device_pairs.record(db, self.first.scope, root))
        with self.assertRaises(ValueError):
            self.left.collect(self.a, mid)

    def test_expired_sender_accepts_only_original_reserved_work(self):
        for notice in (False, True):
            with self.subTest(running_notice=notice):
                mid = self.left.send(self.a, 'ax', '长任务', 'original')
                self.right.receive(self.first.events.pop())
                receipt = self.second.events.pop(0)
                self.left.receive(receipt)
                self.now += 600
                if notice:
                    self.left.tick(self.now)
                self.assertEqual(self.state(mid), 'expired')
                done = dict(receipt, event_id='done-' + mid, kind='result', state='completed', body='已完成')
                for changes in (dict(turn_id='other'), dict(expires_at=self.now + 1),
                                dict(source_instance='new'), dict(revision='other'),
                                dict(kind='status', state='waiting_confirmation')):
                    self.left.receive(dict(done, **changes))
                    self.assertEqual(self.state(mid), 'expired')
                if notice:
                    self.left.receive(dict(receipt, event_id='go-' + mid, kind='status', state='running'))
                    self.assertEqual(self.state(mid), 'running')
                self.now += 3600
                self.left.tick(self.now)
                self.left.receive(done)
                self.left.receive(done)
                self.assertEqual(self.left.collect(self.a, mid)['body'], '已完成')
                with self.monitor.lock:
                    seen = self.monitor.db.execute("""SELECT count(*) FROM device_seen
                             WHERE event_id=? AND incoming=1""", (done['event_id'],)).fetchone()
                self.assertEqual(seen[0], 1)

    def test_receipt_busy_retries_same_event_before_dispatch(self):
        mid = self.left.send(self.a, 'ax', '先收后答', 'original')
        attempts = []
        request = self.second.request

        def full(path, data):
            attempts.append(deepcopy(data['event']))
            if len(attempts) <= 2:
                raise ValueError('busy')
            return request(path, data)

        self.second.request = full
        self.right.receive(self.first.events.pop())
        self.right.tick(self.now)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(self.runtime.calls, [])
        self.now += 10
        self.until(lambda: self.state(mid) == 'completed')
        self.assertEqual(attempts[:3], [attempts[0]] * 3)
        self.assertEqual(attempts[0]['kind'], 'received')
        self.assertEqual(len(self.runtime.calls), 1)

    def test_redelivery_can_finish_pending_receipt_once(self):
        mid = self.left.send(self.a, 'ax', '重复收到', 'original')
        root = self.first.events.pop()
        request = self.second.request

        def full(path, data):
            raise ValueError('busy')

        self.second.request = full
        self.right.receive(root)
        self.second.request = request
        self.right.receive(dict(root, body='同号异文'))
        self.assertEqual(self.second.events, [])
        self.right.receive(root)
        self.right.receive(root)
        self.assertEqual(self.second.events[0], self.second.events[1])
        self.until(lambda: self.state(mid) == 'completed')
        self.assertEqual(len(self.runtime.calls), 1)

    def test_busy_running_result_retries_without_resubmission(self):
        mid = self.left.send(self.a, 'ax', '长任务', 'original')
        self.right.receive(self.first.events.pop())
        self.left.receive(self.second.events.pop())
        # 用 L6 将使用的状态出口模拟 Center 已登记开始，未调用原端执行。
        rec = self.right.records[mid]
        self.right._emit(rec, 'status', state='running')
        self.left.receive(self.second.events.pop())
        attempts = []
        request = self.second.request

        def full(path, data):
            attempts.append(deepcopy(data['event']))
            if len(attempts) == 1:
                raise ValueError('busy')
            return request(path, data)

        self.second.request = full
        self.right._emit(rec, 'result', '已完成', state='completed')
        self.assertEqual(self.state(mid), 'running')
        self.now += 3600
        self.pump()
        self.pump()
        self.assertEqual(self.state(mid), 'completed')
        self.assertEqual(attempts, [attempts[0]] * 2)
        self.assertEqual(self.runtime.calls, [])

    def test_admission_ignores_expired_reverse_wait_before_tick(self):
        old = self.left.send(self.a, 'ax', '旧请求', 'original')
        self.first.events.clear()
        self.now += 600
        new = self.right.send(self.x, 'ax', '新的反向请求', 'original')
        self.left.receive(self.second.events.pop())
        self.assertNotIn('busy', [e.get('state') for e in self.first.events])
        self.until(lambda: self.right.collect(self.x, new)['state'] == 'completed')
        self.assertEqual(self.state(old), 'expired')

    def test_status_and_question_backpressure_preserves_order(self):
        request = self.second.request
        delayed = {}

        def full(path, data):
            event = data['event']
            if event['kind'] in ('status', 'question') and event['kind'] not in delayed:
                delayed[event['kind']] = deepcopy(event)
                raise ValueError('rate_limited')
            return request(path, data)

        self.second.request = full
        self.runtime.states[self.x] = 'closed'
        mid = self.left.send(self.a, 'ax', '时间单位？', 'original')
        self.pump()
        wait_until(lambda: not self.right.workers)
        self.runtime.states[self.x] = 'idle'
        self.until(lambda: self.state(mid) == 'question')
        self.assertEqual(self.sent[2:], [delayed['status'], delayed['question']])
        self.assertEqual(len(self.runtime.calls), 1)

    def test_preserve_pending_running_before_result_and_drop_after_reconnect(self):
        mid = self.left.send(self.a, 'ax', '长任务', 'original')
        self.right.receive(self.first.events.pop())
        self.left.receive(self.second.events.pop())
        request = self.second.request

        def full(path, data):
            raise ValueError('busy')

        self.second.request = full
        rec = self.right.records[mid]
        self.right._emit(rec, 'status', state='running')
        self.second.request = request
        self.right._emit(rec, 'result', '已完成', state='completed')
        self.now += 3600
        self.right.tick(self.now)
        self.right.tick(self.now)
        self.assertEqual([e['state'] for e in self.second.events], ['running', 'completed'])
        self.second.events.clear()
        self.second.request = full
        self.left.send(self.a, 'ax', '另一轮', 'original')
        self.right.receive(self.first.events.pop())
        self.second.devices[0]['instance_id'] = 'replacement'
        self.second.request = request
        self.right.tick(self.now)
        self.assertEqual(self.second.events, [])
        self.assertFalse(self.runtime.calls)

    def test_expiring_inflight_status_preserves_reserved_work(self):
        mid = self.left.send(self.a, 'ax', '长任务', 'original')
        self.right.receive(self.first.events.pop())
        self.left.receive(self.second.events.pop())
        request = self.second.request
        attempts = []

        def delayed(path, data):
            attempts.append(deepcopy(data['event']))
            if len(attempts) == 1:
                raise ValueError('busy')
            if len(attempts) == 2:
                self.now += 1
                raise ValueError('expired')
            return request(path, data)

        self.second.request = delayed
        rec = self.right.records[mid]
        self.right._emit(rec, 'status', state='waiting_confirmation')
        self.now += 599
        self.right._emit(rec, 'status', state='running')
        self.right._emit(rec, 'result', '已完成', state='completed')
        self.right.tick(self.now)
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual(self.state(mid), 'expired')
        for _ in range(3):
            self.pump()
        self.assertEqual([e['state'] for e in self.sent], ['running', 'completed'])
        self.assertEqual(self.state(mid), 'completed')
        self.assertFalse(self.runtime.calls)
