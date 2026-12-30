"""本机问答仅允许已配对的原会话在当前任务内收发。"""
from argparse import Namespace
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from unittest import TestCase
from unittest.mock import patch

from link.consult_cli import _call
from link.local_consultation import Exchange, run
from link.ported import read_json, write_json
from tests.test_transcript import DesktopFiles, SID, event, lines


class LocalTurnTest(DesktopFiles):
    def test_task_switch(self):
        from link.local_consultation import _turn
        self.codex()
        self.enterContext(chdir(self.root))
        self.file.write_bytes(lines(self.header, event('task_started', turn_id='first')))
        cache = {}
        self.assertEqual(_turn(SID, cache), 'first')
        with self.file.open('ab') as stream:
            stream.write(lines(event('turn_aborted', turn_id='first')))
        self.assertIsNone(_turn(SID, cache))
        with self.file.open('ab') as stream:
            stream.write(lines(event('task_started', turn_id='next')))
        self.assertEqual(_turn(SID, cache), 'next')


class LocalConsultationTest(TestCase):
    def setUp(self):
        self.valid = True
        self.pair = dict(codex='current', dsh='selected')
        self.link = Exchange(self.pair, 'test question', lambda: self.valid)
        self.output = self.enterContext(patch('builtins.print'))

    def call(self, op='pull', **data):
        return self.link.handle(self.pair | dict(op=op) | data)

    def test_pair(self):
        for wrong in [dict(codex='other'), dict(dsh='other')]:
            self.assertEqual(self.call(**wrong), dict(error='unauthorized'))
        self.assertEqual(self.call('pull', state='busy'), dict(status='queued'))
        item = self.call(state='idle')
        self.assertEqual(item['body'], 'test question')
        self.assertNotIn('body', self.call(state='idle'))
        self.assertEqual(self.call('result', id='wrong', answer='x'), dict(error='invalid'))
        self.assertEqual(self.call('result', id=item['id'], answer='ok'), dict(status='answered'))
        self.assertTrue(self.link.done)

    def test_closed(self):
        self.assertEqual(self.call(state='closed'), dict(status='waiting_confirmation'))
        self.assertNotIn('body', self.call(state='idle'))

    def test_closed_before_reply(self):
        first = self.call(state='idle')
        reverse = self.call('result', id=first['id'], answer='ok', question='commit?')
        self.assertEqual(self.call(state='closed'), dict(status='waiting_confirmation'))
        self.assertIn('error', self.call('reply', id=reverse['id'], body='too late'))

    def test_revoke(self):
        item = self.call(state='idle')
        self.valid = False
        self.assertEqual(self.call('result', id=item['id'], answer='late'), dict(error='revoked'))
        self.assertTrue(self.link.done)

    def test_expiry(self):
        self.link.deadline = 0
        self.assertEqual(self.call(state='idle'), dict(error='expired'))
        self.assertTrue(self.link.done)
        self.assertEqual(self.link.status, 'expired')

    def test_busy_before_delivery(self):
        first = self.call(state='idle')
        self.assertEqual(self.call('result', id=first['id'], error='busy'), dict(status='queued'))
        self.assertEqual(self.call(state='idle'), first)
        self.assertEqual(self.call('result', id=first['id'], error='failed'), dict(status='failed'))
        self.assertNotIn('body', self.call(state='idle'))

    def test_reverse(self):
        item = self.call(state='idle')
        result = self.call('result', id=item['id'], answer='version', question='commit?')
        self.assertNotEqual(result['id'], item['id'])
        self.assertEqual(result['status'], 'question')
        self.assertNotIn('body', self.call(state='idle'))
        self.assertEqual(self.call('reply', id=item['id'], body='bad'), dict(error='invalid'))
        self.assertEqual(self.call('reply', id=result['id'], body='hash'), dict(status='queued'))
        self.assertEqual(self.call('reply', id=result['id'], body='dup'), dict(error='invalid'))
        follow = self.call(state='idle')
        self.assertEqual(follow['body'], 'hash')
        self.assertTrue(follow['reply'])
        self.assertEqual(follow['id'], result['id'])
        self.assertEqual(self.call('result', id=follow['id'], answer='ack'), dict(status='answered'))

    def test_local_server(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        folder = root / 'desktop_observer' / 'consultation'
        address = folder / 'local.json'
        write_json(folder / 'dsh_plugin' / 'pair.json', self.pair)
        self.enterContext(patch('link.local_consultation._valid', return_value=True))
        self.enterContext(patch('link.local_consultation._turn', return_value='turn'))
        caller = self.enterContext(patch('link.local_consultation._caller', return_value=False))
        args = Namespace(op='local', target='selected', body='question')
        self.assertEqual(run(args, root), dict(error='unauthorized'))
        caller.return_value = True
        results = []
        worker = threading.Thread(target=lambda: results.append(run(args, root)), daemon=True)
        worker.start()
        for _ in range(100):
            if address.exists():
                break
            time.sleep(.02)
        config = read_json(address)
        self.assertNotIn('body', config)
        self.assertEqual(run(args, root), dict(error='busy'))
        invalid = _call(config | dict(token='bad'), self.pair, op='pull', state='idle')
        self.assertEqual(invalid, dict(error='request_failed'))
        def request(**data):
            return _call(config, self.pair, **data)
        item = request(op='pull', state='idle')
        reverse = request(op='result', id=item['id'], answer='ok', question='version?')
        reply = Namespace(op='reply', id=reverse['id'], body='abc')
        self.assertEqual(run(reply, root), dict(status='queued'))
        item = request(op='pull', state='idle')
        self.assertEqual(item['body'], 'abc')
        request(op='result', id=item['id'], answer='done')
        worker.join(3)
        self.assertEqual(results, [dict(status='complete')])
        self.assertFalse(address.exists())
