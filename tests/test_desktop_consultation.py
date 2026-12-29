"""通过真实监控索引和隔离的通讯端检验授权与队列。"""
import json
import time
from unittest.mock import patch

from link import ui
from tests.test_transcript import DesktopFiles, lines


def wait_until(check, timeout=6):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = check()
        if result:
            return result
        time.sleep(.03)
    raise AssertionError('Timed out waiting for state change')


class ConsultationTest(DesktopFiles):
    def setUp(self):
        super().setUp()
        self.codex()
        self.file.write_bytes(lines(self.header))
        self.server = self.enterContext(ui.make_server(self.home))
        row, = self.server.monitor.discover()
        self.key = row['key']
        self.server.monitor.add(self.key)
        wait_until(lambda: self.server.monitor.snapshot()[0]['status'] == 'ready')

    def test_disabled_by_default(self):
        self.assertTrue(hasattr(self.server, 'consultation'))
        self.assertFalse(self.server.consultation.handle('qa_state', {})['connected'])
        self.assertFalse((self.home / 'desktop_observer' / 'consultation' / 'profile.json').exists())

    def connect(self, modern=True):
        self.qa = self.server.consultation
        self.out = []
        self.cards = []

        def post(store, settings, path, request, **kwargs):
            reply = dict(user_id='bob', agents=[], items=[])
            if modern:
                reply['desktop_qa'] = 1
            if path == 'send':
                self.out.extend(request['items'])
                return dict(reply, results=[dict(ok=True, id=m['id']) for m in request['items']])
            self.cards.extend(request.get('agents', []))
            time.sleep(.04)
            return reply

        self.enterContext(patch('link.relaylink._post', side_effect=post))
        self.enterContext(patch('link.consult_runtime.supported', return_value=True))
        self.enterContext(patch('link.consult_runtime.can_serve', return_value=True))
        self.addCleanup(self.qa.close)
        self.qa.handle('qa_configure', dict(url='https://example.org', token='q' * 40, connection=''))
        if not modern:
            return
        wait_until(lambda: self.qa.handle('qa_state', {})['connected'])
        self.bind()

    def bind(self):
        state = self.qa.handle('qa_state', {})
        previous = state['bindings'][0]['revision'] if state['bindings'] else ''
        self.qa.handle('qa_bind', dict(key=self.key, role='serving', users=['alice'],
                                       connection=state['connection'], previous_revision=previous,
                                       name='相机', description='驱动', capabilities=['frame']))
        self.card = self.qa.handle('qa_state', {})['bindings'][0]

    def receive(self, index, **change):
        data = dict(id=f'q{index}', kind='ask', to='bob', agent_id=self.card['agent_id'],
                    revision=self.card['revision'], cap='frame', body='PRIVATE QUESTION',
                    reply_id=f'r{index}', ticket=f'q{index}.secret', conversation_id='conversation',
                    expires_at=int(time.time()) + 600)
        data['from'] = 'alice'
        with self.qa.lock:
            self.qa.receive(data | change)

    def test_unsupported_center(self):
        self.connect(False)
        wait_until(lambda: self.qa.handle('qa_state', {})['error'] == 'unsupported')
        with self.assertRaises(ValueError):
            self.bind()
        self.assertEqual(self.cards, [])

    def test_lost_first_desktop_poll(self):
        qa = self.server.consultation
        modes = []

        def post(store, settings, path, request, **kwargs):
            if request.get('logout'):
                return
            modes.append(request.get('desktop_qa'))
            if len(modes) == 2:
                raise OSError('Response lost')
            time.sleep(.04)
            return dict(user_id='bob', agents=[], items=[], desktop_qa=1)

        self.enterContext(patch('link.relaylink._post', side_effect=post))
        self.addCleanup(qa.close)
        qa.handle('qa_configure', dict(url='https://example.org', token='q' * 40, connection=''))
        wait_until(lambda: qa.handle('qa_state', {})['connected'])
        self.assertEqual(modes[:3], [None, 1, 1])

    def test_unsafe_runtime(self):
        self.connect()
        with patch('link.consult_runtime.can_serve', return_value=False):
            rejected = self.qa.handle('qa_bind', dict(key=self.key, role='serving', users=['carol'],
                                      connection=self.qa.handle('qa_state', {})['connection'],
                                      previous_revision=self.card['revision'],
                                      name='更新', description='测试', capabilities=['frame']))
        self.assertEqual(rejected, {'error': 'unsafe_runtime'})
        self.assertEqual(self.qa.handle('qa_state', {})['bindings'][0]['users'], ['alice'])

    def test_stale_form_cannot_restore_access(self):
        self.connect()
        state = self.qa.handle('qa_state', {})
        form = dict(key=self.key, role='private', previous_revision=self.card['revision'],
                    connection=state['connection'])
        self.qa.handle('qa_bind', form)
        with self.assertRaises(ValueError):
            self.qa.handle('qa_bind', form)
        with self.assertRaises(ValueError):
            self.qa.handle('qa_configure', dict(url='', token='', connection=''))
        self.assertEqual(self.qa.handle('qa_state', {})['bindings'][0]['role'], 'private')

    def test_missing_record_rejects_waiting_request(self):
        self.connect()
        self.enterContext(patch('link.consult_runtime.state', return_value='closed'))
        self.receive(10)
        wait_until(lambda: self.qa.handle('qa_state', {})['pending'])
        self.file.unlink()
        wait_until(lambda: any(m.get('reason') == 'unavailable' for m in self.out))
        self.assertEqual(self.qa.handle('qa_state', {})['pending'], [])

    def test_expired_restore(self):
        self.connect()
        self.enterContext(patch('link.consult_runtime.state', return_value='closed'))
        self.receive(8)
        item, = wait_until(lambda: self.qa.handle('qa_state', {})['pending'])
        with patch('time.time', return_value=item['expires_at']):
            with self.assertRaises((KeyError, ValueError)):
                self.qa.handle('qa_decide', dict(id=item['id'], decision='resume'))
        self.assertEqual(self.qa.handle('qa_state', {})['pending'], [])

    def test_restart_changes_revision(self):
        self.connect()
        self.qa.close()
        with patch.object(type(self.qa), '_run'):
            restarted = type(self.qa)(self.server.monitor, self.server.server_port)
            self.addCleanup(restarted.close)
            card, = restarted.handle('qa_state', {})['bindings']
            self.assertNotEqual(card['revision'], self.card['revision'])
            self.assertEqual(card['agent_id'], self.card['agent_id'])

    def test_rebind_during_answer(self):
        self.connect()
        self.enterContext(patch('link.consult_runtime.state', return_value='idle'))
        retained = []

        def answer(row, body, resume, valid, started):
            started()
            self.bind()
            retained.append(valid())
            return 'obsolete'

        self.enterContext(patch('link.consult_runtime.answer', side_effect=answer))
        self.receive(1)
        wait_until(lambda: retained)
        self.assertEqual(retained, [False])
        self.assertFalse(any(item['kind'] == 'answer' for item in self.out))

    def test_busy_limit(self):
        self.connect()
        self.enterContext(patch('link.consult_runtime.state', return_value='busy'))
        for index in range(6):
            self.receive(index)
        wait_until(lambda: any(m.get('reason') == 'busy' for m in self.out))
        wait_until(lambda: any(c['availability'] == 'busy' for c in self.cards))
        self.assertEqual({m['ref'] for m in self.out if m['kind'] == 'ack'}, {f'q{i}' for i in range(5)})
        self.assertFalse(any(b'PRIVATE QUESTION' in p.read_bytes() for p in self.qa.root.rglob('*') if p.is_file()))

    def test_monitor_blocks_restore_during_task(self):
        self.connect()
        with self.file.open('ab') as stream:
            stream.write(lines(dict(type='event_msg', payload=dict(type='task_started'))))
        wait_until(lambda: self.server.monitor.snapshot()[0]['task'] == 'running')
        state = self.enterContext(patch('link.consult_runtime.state', return_value='offline'))
        self.receive(7)
        wait_until(lambda: any(item.get('ref') == 'q7' for item in self.out))
        self.assertFalse(state.called)
        with self.file.open('ab') as stream:
            stream.write(lines(dict(type='event_msg', payload=dict(type='task_complete'))))
        wait_until(lambda: self.qa.handle('qa_state', {})['pending'])
        self.assertEqual(state.call_args.args[0]['task'], 'completed')

    def test_revoke(self):
        self.connect()
        self.enterContext(patch('link.consult_runtime.state', return_value='closed'))
        self.receive(1, **{'from': 'mallory'})
        self.receive(2, expires_at=int(time.time()) - 1)
        self.receive(3)
        pending, = wait_until(lambda: self.qa.handle('qa_state', {})['pending'])
        self.assertEqual(pending['from'], 'alice')
        self.assertFalse(any(m['reply_id'] != 'r3' for m in self.out))
        with self.assertRaises(ValueError):
            self.qa.handle('remove', {'key': self.key})
        with patch('link.consult_runtime.archive', return_value=False):
            result = self.qa.handle('qa_remove', dict(key=self.key, revision=self.card['revision'], archive=True))
        self.assertFalse(result['archived'])
        self.assertEqual(self.server.monitor.snapshot(), [])
        self.assertEqual(self.qa.handle('qa_state', {})['bindings'], [])
        with self.assertRaises((KeyError, ValueError)):
            self.qa.handle('qa_decide', dict(id=pending['id'], decision='resume'))
        self.assertTrue(self.file.exists())

    def test_duplicate(self):
        self.connect()
        self.enterContext(patch('link.consult_runtime.state', return_value='idle'))
        calls = []

        def answer(row, body, resume, valid, started):
            started()
            calls.append((body, resume, valid()))
            return 'final'

        self.enterContext(patch('link.consult_runtime.answer', side_effect=answer))
        self.receive(9)
        self.receive(9)
        wait_until(lambda: any(m['kind'] == 'answer' for m in self.out))
        self.receive(9)
        self.assertEqual(calls, [('PRIVATE QUESTION', False, True)])
        self.assertNotIn('q' * 40, json.dumps(self.qa.handle('qa_state', {})))
        self.assertFalse(any('sid' in c or 'root' in c for c in self.cards))
