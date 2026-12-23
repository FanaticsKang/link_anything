"""在两个独立数据根上检查提问、回件与持久化去重。"""
import tempfile
import unittest

from link import native_ask, peers, remote_ask, sessions
from tests.test_peers import make_user, serve


class TestRelayLink(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a, self.caller = make_user(tmp.name, 'alice')
        self.b, self.target = make_user(tmp.name, 'bob', 'claude')
        peers.configure(self.a, 'https://center.test', 'a' * 43)
        peers.configure(self.b, 'https://center.test', 'b' * 43)
        serve(self.b, self.target)
        self.publish()
        self.sent = native_ask.ask(self.a, self.caller, 'extrinsics', '坐标方向？', to=self.target)
        ask, = remote_ask.pending(self.a)
        self.ask = {**ask, 'from': 'alice', 'ticket': ask['id'] + '.proof'}

    def publish(self):
        card, = peers.card(self.b, 'bob')
        del card['allowed_users']
        peers.update(self.a, peers.config(self.a), 'alice', [dict(card, owner_id='bob')])
        peers.update(self.b, peers.config(self.b), 'bob', [])

    def deliver(self):
        remote_ask.receive(self.b, [self.ask])
        q = native_ask.take_one(self.b, self.target)
        native_ask.answer(self.b, self.target, q['id'], '雷达到相机')
        return next(i for i in remote_ask.pending(self.b) if i['kind'] == 'answer') | {'from': 'bob'}

    def test_private_requester_receives_only_own_answer(self):
        answer = self.deliver()
        self.assertEqual(peers.card(self.a, 'alice'), [])
        for change in ({'from': 'carol'}, {'to': 'carol'}, {'reply_id': 'wrong'}, {'revision': 'wrong'},
                       {'ticket': 'other.proof'}, {'agent_id': 'wrong'}, {'attachments': ['forbidden']}):
            remote_ask.receive(self.a, [answer | change])
            self.assertEqual(native_ask.records(self.a)[0]['status'], 'sending')
        remote_ask.receive(self.a, [answer, answer])
        reply = native_ask.collect(self.a, self.caller, self.sent['ask'])
        self.assertEqual(reply['answer'], '雷达到相机')
        self.assertEqual(reply['reply_to'], self.sent['id'])
        self.assertEqual(native_ask.collect(self.a, self.caller, self.sent['ask'])['status'], 'collected')

    def test_stale_revision_after_republish(self):
        serve(self.b, self.target, revision='b' * 32)
        self.publish()
        remote_ask.receive(self.b, [self.ask])
        self.assertIsNone(native_ask.take_one(self.b, self.target))
        self.assertEqual(remote_ask.pending(self.a), [])
        self.assertEqual(native_ask.collect(self.a, self.caller, self.sent['ask'])['status'], 'failed')

    def test_ack_lost_does_not_duplicate(self):
        remote_ask.receive(self.b, [self.ask])
        ack, = remote_ask.pending(self.b)
        self.assertEqual(ack['kind'], 'ack')
        remote_ask.confirm(self.b, [ack])
        self.assertEqual(remote_ask.pending(self.b), [])
        remote_ask.receive(self.b, [self.ask, self.ask])
        second, = remote_ask.pending(self.b)
        remote_ask.receive(self.a, [second | {'from': 'bob'}])
        self.assertEqual(native_ask.records(self.a)[0]['status'], 'queued')
        self.assertEqual(remote_ask.pending(self.a), [])
        delivered_question_count = len(native_ask.records(self.b))
        self.assertEqual(delivered_question_count, 1)
        self.assertIsNotNone(native_ask.take_one(self.b, self.target))
        self.assertIsNone(native_ask.take_one(self.b, self.target))

    def test_revoke_during_answer(self):
        self.deliver()
        sessions.update_session(self.b, self.target, users=[])
        self.assertFalse(any(i['kind'] == 'answer' for i in remote_ask.pending(self.b)))

    def test_terminal_or_file_payload_is_never_enqueued(self):
        remote_ask.receive(self.b, [self.ask | {'kind': 'terminal'}, self.ask | {'attachments': ['file']}])
        self.assertEqual(native_ask.records(self.b), [])

    def test_pending_records_close_when_credentials_change(self):
        remote_ask.receive(self.b, [self.ask])
        self.assertTrue(native_ask.pending(self.b, self.target))
        peers.configure(self.b, '', '')
        self.assertFalse(native_ask.pending(self.b, self.target))
        self.assertEqual(native_ask.records(self.b)[0]['status'], 'failed')
        peers.configure(self.a, 'https://other.test', 'x' * 43)
        self.assertEqual(native_ask.collect(self.a, self.caller, self.sent['ask'])['status'], 'failed')

    def test_ack_never_rolls_processing_back(self):
        remote_ask.receive(self.b, [self.ask])
        native_ask.take_one(self.b, self.target)
        packets = remote_ask.pending(self.b)
        remote_ask.receive(self.a, [i | {'from': 'bob'} for i in reversed(packets)])
        self.assertEqual(native_ask.records(self.a)[0]['status'], 'processing')

    def test_revoke_after_batch_selection(self):
        answer = self.deliver()
        del answer['from']
        sessions.update_session(self.b, self.target, users=[])
        self.assertEqual(remote_ask.recheck(self.b, [answer]), [])

    def test_restart_rejects_interrupted_claim(self):
        remote_ask.receive(self.b, [self.ask])
        native_ask.take_one(self.b, self.target)
        native_ask.interrupt(self.b)
        packets = remote_ask.pending(self.b)
        remote_ask.receive(self.a, [i | {'from': 'bob'} for i in packets])
        record, = native_ask.records(self.a)
        self.assertEqual((record['status'], record['reason']), ('failed', 'interrupted'))

    def test_rejected_question_retries_until_end_to_end_ack(self):
        remote_ask.receive(self.b, [self.ask])
        native_ask.take_one(self.b, self.target)
        native_ask.interrupt(self.b)
        packets = remote_ask.pending(self.b)
        remote_ask.confirm(self.b, packets)
        retry, = remote_ask.pending(self.b)
        self.assertEqual(retry['kind'], 'reject')
        remote_ask.receive(self.a, [retry | {'from': 'bob'}])
        ack, = remote_ask.pending(self.a)
        self.assertEqual(ack['ref'], retry['id'])
        remote_ask.receive(self.b, [ack | {'from': 'alice'}])
        self.assertEqual(remote_ask.pending(self.b), [])

    def test_lost_ack_after_leave(self):
        answer = self.deliver()
        remote_ask.receive(self.a, [answer])
        remote_ask.confirm(self.a, remote_ask.pending(self.a))
        sessions.leave_session(self.a, self.caller)
        remote_ask.receive(self.a, [answer | {'body': 'wrong'}, answer | {'ticket': 'bad'}])
        self.assertEqual(remote_ask.pending(self.a), [])
        remote_ask.receive(self.a, [answer])
        ack, = remote_ask.pending(self.a)
        self.assertEqual((ack['kind'], ack['ref']), ('ack', answer['id']))
        self.assertNotIn('body', ack)
        self.assertEqual(len(native_ask.records(self.a)), 1)

    def test_busy_watcher_preserves_reply_and_refuses_new_request(self):
        from link.ported import write_json
        answer = self.deliver()
        write_json(self.b.root / 'native' / 'listeners' / (self.target + '.json'),
                   dict(revision=self.ask['revision'], rearming=True, until=0))
        remote_ask.receive(self.b, [self.ask | {'id': 'q2', 'ticket': 'q2.proof'}])
        self.assertEqual(len(native_ask.records(self.b)), 1)
        self.assertTrue(any(msg['id'] == answer['id'] for msg in remote_ask.pending(self.b)))

    def test_lost_rejection_ack_after_leave(self):
        remote_ask.receive(self.b, [self.ask])
        native_ask.take_one(self.b, self.target)
        native_ask.interrupt(self.b)
        reply = next(m for m in remote_ask.pending(self.b) if m['kind'] == 'reject') | {'from': 'bob'}
        remote_ask.receive(self.a, [reply])
        remote_ask.confirm(self.a, remote_ask.pending(self.a))
        sessions.leave_session(self.a, self.caller)
        remote_ask.receive(self.a, [reply | {'reason': 'different'}, reply | {'revision': 'old'}])
        self.assertEqual(remote_ask.pending(self.a), [])
        remote_ask.receive(self.a, [reply])
        ack, = remote_ask.pending(self.a)
        self.assertEqual((ack['kind'], ack['ref']), ('ack', reply['id']))
        self.assertNotIn('body', ack)
