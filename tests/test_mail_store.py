"""验证通讯记录的领取边界、关联和继承。"""
import unittest

from link import mail_store as mail
from tests import test_mail_identity


class TestMailStore(unittest.TestCase):
    join = test_mail_identity.TestMailIdentity.join

    def setUp(self):
        test_mail_identity.TestMailIdentity.setUp(self)
        mail.bind(self.store, self.agent, self.agent)
        self.me = mail.identity(self.store, self.old)
        self.me.pop('binding_version')
        self.peer = dict(user_id='alice', device_id='d', agent_id='a')
        self.scope = mail.context(self.store)

    def item(self, mid, **fields):
        return dict(dict(message_id=mid, sender=self.peer, recipient=self.me, seq=1,
                         conversation_id='topic', connection_id='c', body='review', kind='request',
                         created_at=1, attachments=[], reply_to=None), **fields)

    def send(self, mid, **fields):
        item = self.item(mid, sender=self.me, recipient=self.peer, **fields)
        item.pop('seq')
        return mail.enqueue(self.store, self.old, item)

    def receive(self, item):
        self.assertTrue(mail.ingest(self.store, item))
        self.assertFalse(mail.ingest(self.store, item))
        mail.mark(self.store, self.scope, item, 'received')

    def test_reply_settles_only_named_request(self):
        first_id = self.send('one')
        second_id = self.send('two')
        for item in mail.pending(self.store):
            mail.mark(self.store, self.scope, item, 'stored')
        self.receive(self.item('other', kind='message'))
        self.receive(self.item('wrong', kind='message', conversation_id='other', reply_to=first_id, seq=2))
        self.assertEqual(len(mail.history(self.store, self.old)), 2)
        self.receive(self.item('reply', reply_to=first_id, seq=3))
        pending_ids = [m['message_id'] for m in mail.history(self.store, self.old) if m['pending_reply']]
        self.assertEqual(pending_ids, [second_id])
        items = mail.take(self.store, self.old, mail.event(self.store, self.old))
        self.assertEqual([m['seq'] for m in items], [1, 2, 3])
        self.send('answer', kind='message', reply_to='reply')
        self.assertTrue(mail.history(self.store, self.old)[1]['pending_reply'])
        mail.mark(self.store, self.scope, mail.pending(self.store)[0], 'stored')
        self.assertFalse(mail.history(self.store, self.old)[1]['pending_reply'])

    def test_rebind_and_freeze(self):
        item = self.item('last', seq=2)
        mail.ingest(self.store, item)
        self.assertFalse(mail.history(self.store, self.old))
        self.assertIsNone(mail.event(self.store, self.old))
        self.receive(self.item('first'))
        event = mail.event(self.store, self.old)
        mail.mark(self.store, self.scope, item, 'frozen', 'revoked')
        new = self.join()
        mail.bind(self.store, self.agent, new['agent_id'])
        with self.assertRaises(ValueError):
            mail.take(self.store, new, event)
        self.assertEqual(len(mail.take(self.store, new, mail.event(self.store, new))), 1)
        self.assertTrue(mail.history(self.store, new)[0]['pending_reply'])
        mail.mark(self.store, self.scope, item, 'received')
        mail.take(self.store, new, mail.event(self.store, new))
        page = mail.history(self.store, new, 'topic')
        self.assertEqual(mail.history(self.store, new, before=page[0]['record_id']), page[1:])

    def test_late_ack_and_duplicate_event(self):
        item = self.item('one')
        self.receive(item)
        event = mail.event(self.store, self.old)
        self.assertEqual(event, mail.event(self.store, self.old))
        self.receive(self.item('two', seq=2))
        self.assertEqual(len(mail.take(self.store, self.old, event)), 1)
        with self.assertRaises(ValueError):
            mail.take(self.store, self.old, event)
        mail.mark(self.store, self.scope, item, 'received')
        self.assertEqual(len(mail.pending(self.store, 'claimed')), 1)
        mail.mark(self.store, self.scope, item, 'taken')
        self.assertEqual(mail.history(self.store, self.old)[0]['status'], 'taken')
        with self.assertRaises(ValueError):
            mail.ingest(self.store, dict(item, body='changed'))
        with self.assertRaises(ValueError):
            mail.ingest(self.store, item, scope=dict(self.scope, instance='old'))

    def test_reply_before_storage_confirmation(self):
        self.send('late')
        self.receive(self.item('reply', reply_to='late', kind='message'))
        mail.mark(self.store, self.scope, mail.pending(self.store)[0], 'stored')
        self.assertFalse(mail.history(self.store, self.old)[0]['pending_reply'])

    def test_redelivery_after_restore(self):
        item = self.item('restored', attachments=[dict(attachment_id='file', sha256='original')])
        mail.ingest(self.store, item)
        mail.mark(self.store, self.scope, item, 'frozen', 'revoked')
        mail.mark(self.store, self.scope, item, 'received', connection_id='new',
                  attachments=[dict(item['attachments'][0], local_id='copy')])
        self.assertFalse(mail.ingest(self.store, dict(item, connection_id='new')))
        with self.assertRaises(ValueError):
            mail.ingest(self.store, dict(item, attachments=[dict(attachment_id='file', sha256='other')]))
        self.assertEqual(len(mail.pending(self.store, 'received')), 1)
