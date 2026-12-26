"""独立通讯同步与附件完整性。"""
import hashlib
import unittest
from unittest.mock import patch

from link import mail_files, mail_store as mail, mail_sync as sync, peers, relaylink
from tests import test_mail_store


class TestMailSync(unittest.TestCase):
    def setUp(self):
        test_mail_store.TestMailStore.setUp(self)
        self.item = test_mail_store.TestMailStore.item(self, 'mid')
        self.settings = peers.config(self.store)
        self.ack_count = 0
        self.status = 'stored'
        self.transport = patch.object(relaylink, '_post', side_effect=self.respond)
        self.post = self.transport.start()
        self.addCleanup(self.transport.stop)

    def respond(self, store, settings, path, request):
        op = path.split('/')[-1]
        result = dict(user_id='bob', version=0, items=[], status=self.status, connection_id='c')
        if op == 'poll' and self.status == 'stored':
            result['items'] = [self.item]
        if op == 'ack':
            self.ack_count += 1
            self.status = 'received'
            raise OSError('Lost response')
        return result

    def exchange(self):
        sync.exchange(self.store, self.settings)

    def test_ack_only_after_local_commit(self):
        with patch.object(mail, 'ingest', side_effect=OSError('Disk full')), self.assertRaises(OSError):
            self.exchange()
        self.assertEqual(self.ack_count, 0)
        with self.assertRaises(OSError):
            self.exchange()
        self.exchange()
        ack_count = self.ack_count
        inbox_count = len(mail.pending(self.store, 'received'))
        self.assertEqual((ack_count, inbox_count), (1, 1))
        self.status = 'frozen'
        self.assertIsNone(sync.check(self.store, self.old))
        self.assertEqual(len(mail.pending(self.store, 'frozen')), 1)
        self.status = 'received'
        self.exchange()
        self.post.side_effect = OSError()
        with self.assertRaises(OSError):
            sync.check(self.store, self.old)

    def test_independent_registration(self):
        peers.update(self.store, self.settings, error='instance_conflict')
        self.item['attachments'] = []
        with self.assertRaises(OSError):
            self.exchange()
        self.assertEqual(self.ack_count, 1)
        self.post.side_effect = sync.Rejected('unsupported')
        with self.assertRaises(ValueError):
            self.exchange()
        self.assertEqual(sync.state(self.store)['error'], 'unsupported')

    def test_changed_account(self):
        def switch(*args):
            peers.configure(self.store, 'https://other', 'y' * 43)
            return dict(user_id='bob', version=0)

        self.post.side_effect = switch
        with self.assertRaises(ValueError):
            self.exchange()
        with self.assertRaises(ValueError):
            mail.context(self.store)

    def test_incomplete_or_revoked(self):
        self.item['attachments'] = [dict(attachment_id='a', name='file', size=3,
                                         sha256=hashlib.sha256(b'abc').hexdigest(), media='files')]
        for failure in (dict(user_id='bob', chunk='YQ=='), sync.Rejected('revoked')):
            self.post.side_effect = [dict(user_id='bob', version=0), dict(user_id='bob', items=[self.item]), failure]
            with self.assertRaises(ValueError):
                self.exchange()
            self.assertFalse(mail.pending(self.store, 'unconfirmed'))
            self.assertFalse(mail_files.path(self.store, dict(self.item, direction='in'),
                                             self.item['attachments'][0]).exists())

    def test_snapshot(self):
        source = self.store.root / 'file.txt'
        source.write_bytes(b'abc')
        attachment, = mail_files.snapshot(self.store, [source])
        source.write_bytes(b'xyz')
        self.assertEqual(mail_files.path(self.store, dict(direction='out'), attachment).read_bytes(), b'abc')

    def test_full_queue_still_receives_and_checks(self):
        mail.enqueue(self.store, self.old, dict(recipient=self.peer, connection_id='c', body='Review',
                                               kind='request', attachments=[], created_at=1))
        for index in range(2):
            item = dict(self.item, message_id=str(index), seq=index + 1)
            replies = [dict(user_id='bob', version=0), sync.Rejected('queue_full')]
            if index:
                replies.append(dict(user_id='bob', status='frozen', connection_id='c', reason='revoked'))
            replies.extend([dict(user_id='bob', items=[item]),
                            dict(user_id='bob', status='received', connection_id='c')])
            self.post.side_effect = replies
            self.exchange()
            self.assertEqual(len(mail.pending(self.store)), 1)
            self.assertEqual(len(mail.pending(self.store, 'received')), 1)
            self.assertEqual(len(mail.pending(self.store, 'frozen')), index)

    def test_full_queue_blocks_only_same_user_and_device(self):
        for mid, peer in [('first', self.peer), ('second', dict(self.peer, agent_id='other')),
                          ('third', dict(self.peer, device_id='other')), ('fourth', dict(self.peer, user_id='ann'))]:
            mail.enqueue(self.store, self.old, dict(recipient=peer, connection_id='c', body='Review',
                                                   kind='request', attachments=[], created_at=1, message_id=mid))
        sent = []

        def respond(store, settings, path, request):
            if path != 'mail/send':
                return dict(user_id='bob', version=0, items=[])
            sent.append(request['message_id'])
            if len(sent) == 1:
                raise sync.Rejected('queue_full')
            return dict(user_id='bob', message_id=request['message_id'], status='stored')

        self.post.side_effect = respond
        self.exchange()
        self.assertEqual(sent, ['first', 'third', 'fourth'])
        self.assertEqual([m['message_id'] for m in mail.pending(self.store)], ['first', 'second'])
        self.exchange()
        self.assertEqual(sent[-2:], ['first', 'second'])

    def test_repair_before_ack(self):
        attachment = dict(attachment_id='a', name='file', size=3,
                          sha256=hashlib.sha256(b'abc').hexdigest(), media='files')
        self.item['attachments'] = [attachment]
        mail.ingest(self.store, self.item)
        file = mail_files.path(self.store, dict(self.item, direction='in'), attachment)
        file.parent.mkdir(parents=True)
        for damaged in (True, False):
            if damaged:
                file.write_bytes(b'xyz')
            self.post.side_effect = [dict(user_id='bob', version=0), dict(user_id='bob', status='stored'),
                                     dict(user_id='bob', chunk='YWJj'), OSError('Lost receipt')]
            with self.assertRaisesRegex(OSError, 'Lost receipt'):
                self.exchange()
            self.assertEqual(file.read_bytes(), b'abc')
            self.assertEqual(self.post.call_args.args[2], 'mail/ack')
            file.unlink()

    def test_publication_and_rejected_send(self):
        card = dict(agent_id=self.agent, name='Test', visibility='protected', users=['alice'],
                    direction='both', files=False, images=True)
        sync.configure(self.store, card)
        envelope = dict(recipient=self.peer, connection_id='c', body='Review', kind='request',
                        attachments=[], created_at=1)
        mail.enqueue(self.store, self.old, envelope)
        self.post.side_effect = [dict(user_id='bob', version=0), dict(user_id='bob', version=1),
                                 sync.Rejected('direction_denied'), dict(user_id='bob', items=[])]
        self.exchange()
        self.assertEqual(sync.state(self.store)['published'], 1)
        self.assertEqual(self.post.call_args_list[1].args[3]['agents'], [card])
        self.assertEqual(mail.history(self.store, self.old)[0]['reason'], 'direction_denied')
        sync.configure(self.store, dict(agent_id=self.agent))
        self.assertFalse(sync.state(self.store)['agents'])

    def test_unsupported_before_first_registration(self):
        peers.configure(self.store, 'https://other', 'z' * 43)
        self.transport.stop()
        with patch('link.relaylink.http.client.HTTPSConnection') as connection:
            connection.return_value.getresponse.return_value.status = 404
            with self.assertRaisesRegex(ValueError, 'unsupported'):
                sync.publish(self.store)
        self.assertEqual(sync.state(self.store)['error'], 'unsupported')
