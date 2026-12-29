"""验证原生通讯入口与离线发件。"""
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from link import mail_store as mail, mail_cli, peers
from tests import test_mail_store


class TestMailCli(unittest.TestCase):
    setUp = test_mail_store.TestMailStore.setUp
    join = test_mail_store.TestMailStore.join
    item = test_mail_store.TestMailStore.item
    receive = test_mail_store.TestMailStore.receive

    def run_mail(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            code = mail_cli.main([*args, '--json'], self.store, self.old)
        return code, json.loads(output.getvalue())

    def connect(self):
        with patch('link.mail_sync.call', side_effect=[
                {'contacts': [dict(self.peer, name='review')]}, {'connection_id': 'c'}]) as call:
            self.assertEqual(self.run_mail('connect', 'review')[1]['connection_id'], 'c')
            self.assertEqual(call.call_args_list[0].args, (self.store, 'contacts', {}))

    def test_connect_rechecks_binding_and_account_after_lookup(self):
        new = self.join()
        for change in ('binding', 'account'):
            def lookup(store, op, data, **kwargs):
                self.assertEqual(op, 'contacts')
                if change == 'binding':
                    mail.bind(store, self.agent, new['agent_id'])
                    mail.bind(store, self.agent, self.agent)
                else:
                    peers.configure(store, 'https://host', 'y' * 43)
                    mail.account(store, peers.config(store), 'bob')
                return {'contacts': [dict(self.peer, name='review')]}

            with self.subTest(change=change), patch('link.mail_sync.call', side_effect=lookup):
                self.assertEqual(self.run_mail('connect', 'review')[0], 1)

    def test_send_without_waiting_for_reply(self):
        self.connect()
        with patch('link.mail_sync.call', side_effect=OSError):
            exit_code, result = self.run_mail('send', 'c', '--type', 'request', '--body', 'check')
            self.assertEqual((exit_code, result['status']), (0, 'pending'))
            other = self.run_mail('send', 'c', '--body', 'new')[1]
            self.assertNotEqual(result['conversation_id'], other['conversation_id'])
            self.assertEqual(mail.pending(self.store)[0]['sender'], self.me)

    def test_reply_and_files(self):
        self.receive(self.item('first'))
        self.assertNotIn('body', self.run_mail('inbox')[1]['items'][0])
        self.assertFalse(self.run_mail('history')[1]['items'])
        mail.take(self.store, self.old, mail.event(self.store, self.old))
        for i in range(51):
            test_mail_store.TestMailStore.send(self, str(i))
        path = self.store.root / 'sample.txt'
        path.write_text('hello')
        result = self.run_mail('reply', 'first', '--body', 'ok', '--file', str(path))[1]
        self.assertEqual(result['conversation_id'], 'topic')
        item = self.run_mail('history')[1]['items'][0]
        self.assertEqual(item['reply_to'], 'first')
        self.assertNotIn(str(path), str(mail.pending(self.store)[-1]))
        self.assertIn('path', item['attachments'][0])
        older = self.run_mail('history', '--conversation', 'topic', '--before', '2')[1]
        self.assertEqual(older['items'][0]['message_id'], 'first')

    def test_rejections(self):
        cards = [dict(self.peer, name='x', agent_id=i) for i in ('a', 'b')]
        with patch('link.mail_sync.call', return_value={'contacts': cards}):
            self.assertEqual(self.run_mail('connect', 'x')[0], 1)
        with patch('link.mail_sync.call', return_value={'connections': []}):
            self.assertEqual(self.run_mail('send', 'bad', '--body', 'x')[0], 1)
        self.connect()
        self.assertEqual(self.run_mail('send', 'c', '--body', ' ')[0], 1)
        with self.assertRaises(SystemExit):
            self.run_mail('send', 'c', '--body', 'x', '--sender', 'a')
        self.old = self.join()
        mail.bind(self.store, self.old['agent_id'], self.old['agent_id'])
        with patch('link.mail_sync.call', side_effect=OSError):
            self.assertEqual(self.run_mail('send', 'c', '--body', 'x')[0], 1)

    def test_connections_and_disconnect(self):
        self.receive(self.item('first'))
        mail.take(self.store, self.old, mail.event(self.store, self.old))
        with patch('link.mail_sync.call', return_value={'contacts': []}) as directory:
            self.run_mail('contacts')
            directory.assert_called_once_with(self.store, 'contacts', {})
        row = dict(connection_id='c', sender=self.peer, recipient=self.me)
        with patch('link.mail_sync.call', side_effect=[
                {'connection_id': 'c'}, {'connections': [row]}, {'connection_id': 'c'}, OSError()]) as call:
            self.run_mail('connect', 'alice/d/a')
            self.assertEqual(call.call_args.args[2]['recipient'], self.peer)
            self.assertEqual(self.run_mail('connections')[1]['connections'], [row])
            self.run_mail('disconnect', 'c')
            self.assertEqual(self.run_mail('reply', 'first', '--body', 'x')[0], 1)
            self.assertEqual(self.run_mail('send', 'c', '--body', 'x')[0], 1)
        self.assertFalse(mail.pending(self.store))

    def test_recheck_and_handover(self):
        self.receive(self.item('one'))
        event = self.run_mail('inbox')[1]['event']
        with patch('link.mail_sync.check', side_effect=ValueError('revoked')):
            self.assertEqual(self.run_mail('take', '--event', event)[0], 1)
        self.assertEqual(mail.event(self.store, self.old), event)
        with patch('link.mail_sync.check', return_value=event):
            self.assertEqual(self.run_mail('take', '--event', event)[0], 0)
        new = self.join()
        mail.bind(self.store, self.agent, new['agent_id'])
        self.assertEqual(self.run_mail('inbox')[0], 1)
        self.old = new
        handover = self.run_mail('inbox')[1]['handover']
        self.assertTrue(handover)
        self.assertEqual(self.run_mail('take', '--event', handover)[0], 0)
        self.assertIsNone(self.run_mail('inbox')[1]['handover'])
        self.assertTrue(mail.history(self.store, new)[0]['pending_reply'])
