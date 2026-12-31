"""本机问答仅允许已配对的原会话在当前任务内收发。"""
from argparse import Namespace
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import shutil
import sqlite3
import subprocess
import threading
import time
from unittest import TestCase, skipUnless
from unittest.mock import patch

from link.consult_cli import _call
from tests.test_local_pairs import PairFiles
from link.local_consultation import Exchange, run
from link.ported import read_json, write_json
from tests.test_transcript import DesktopFiles, SID, OTHER, event, lines


class LocalRouteTest(PairFiles):
    def setUp(self):
        super().setUp()
        self.enterContext(chdir(self.root))
        self.enterContext(patch('link.local_consultation._turn', return_value='running'))
        self.enterContext(patch('link.local_consultation._caller', return_value=True))
        self.enterContext(patch('builtins.print'))
        self.enterContext(patch.dict(os.environ, dict(CODEX_THREAD_ID=SID)))
        self.address = self.monitor.path.parent / 'consultation' / 'routes.json'
        self.add(self.a, self.x, self.y)
        self.add(self.b, self.x)
        self.jobs = []
        self.addCleanup(self.stop_jobs)

    def stop_jobs(self):
        for edge in self.view()['pairs']:
            self.drop(edge['id'])
        for worker, _ in self.jobs:
            worker.join(3)

    def begin(self, target, question):
        args = Namespace(op='local', target=target, body=question)
        results = []
        worker = threading.Thread(target=lambda: results.append(run(args, self.home)), daemon=True)
        worker.start()
        self.jobs.append((worker, results))
        for _ in range(130):
            entry = read_json(self.address, {}).get(target)
            if entry:
                return lambda **data: _call(entry, dict(codex=SID, dsh=target), **data)
            if results:
                break
            time.sleep(.02)
        self.fail(str(results))

    def finish(self):
        for worker, output in self.jobs:
            worker.join(4)
            self.assertFalse(worker.is_alive())
        self.assertEqual(read_json(self.address, {}), {})
        return [o[0] for _, o in self.jobs]

    @skipUnless(shutil.which('node'), 'Node unavailable')
    def test_host_roundtrip(self):
        destinations = ['session-' + SID, 'session-' + OTHER]
        for target in destinations:
            self.begin(target, 'probe')
        host = Path(__file__).with_name('dsh_pair_host.mjs')
        with subprocess.Popen(['node', str(host), *destinations], env=dict(os.environ, LINK_DATA=str(self.home)),
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as process:
            sent = set()
            try:
                deadline = time.monotonic() + 12
                while time.monotonic() < deadline and process.poll() is None:
                    for edge in self.view()['pairs']:
                        if edge['status'] != 'question' or edge['id'] in sent:
                            continue
                        with self.monitor.lock:
                            qid = self.monitor.db.execute('SELECT question FROM local_pairs WHERE id=?',
                                                         (edge['id'],)).fetchone()[0]
                        args = Namespace(op='reply', id=qid, body='ok')
                        self.assertEqual(run(args, self.home), dict(status='queued'))
                        sent.add(edge['id'])
                    if len(sent) == 2 and not read_json(self.address, {}):
                        break
                    time.sleep(.05)
                self.assertIsNone(process.poll())
                self.assertEqual(len(sent), 2)
                self.assertEqual(self.finish(), [dict(status='complete')] * 2)
                state = self.view(self.a)
                for edge in state['pairs']:
                    if edge['codex'] == self.a:
                        history = [row['body'] for row in state['messages'] if row['pair'] == edge['id']]
                        name = 'from ' + destinations[0 if edge['dsh'] == self.x else 1]
                        self.assertEqual(history, ['probe', name, 'where?', 'ok', name])
            finally:
                if process.poll() is None:
                    process.terminate()
                process.communicate(timeout=4)

    def test_concurrent_and_reply(self):
        first = self.begin('session-' + SID, 'first')
        second = self.begin('session-' + OTHER, 'second')
        args = Namespace(op='local', target='session-' + SID, body='extra')
        self.assertEqual(run(args, self.home), dict(error='busy'))
        replies = []
        for route, body in [(second, 'second'), (first, 'first')]:
            item = route(op='pull', state='idle')
            self.assertEqual(item['body'], body)
            result = route(op='result', id=item['id'], answer='answer ' + body, question='which ' + body)
            replies.append(Namespace(op='reply', id=result['id'], body='reply ' + body))
        with patch.dict(os.environ, dict(CODEX_THREAD_ID=OTHER)):
            self.assertEqual(run(replies[0], self.home), dict(error='unauthorized'))
        for route, reply in [(first, replies[1]), (second, replies[0])]:
            self.assertEqual(run(reply, self.home), dict(status='queued'))
            follow = route(op='pull', state='idle')
            self.assertEqual(follow['body'], reply.body)
            route(op='result', id=follow['id'], answer='ack')
        self.assertEqual(self.finish(), [dict(status='complete')] * 2)
        self.assertEqual(self.view(self.b)['messages'], [])
        state = self.view(self.a)
        self.assertEqual(len(state['messages']), 10)
        for edge in state['pairs']:
            if edge['codex'] != self.a:
                continue
            messages = [r for r in state['messages'] if r['pair'] == edge['id']]
            self.assertEqual([m['kind'] for m in messages], ['ask', 'answer', 'question', 'reply', 'answer'])
            self.assertEqual(messages[3]['body'], 'reply ' + messages[0]['body'])

    def test_shared_target_waits_for_owner(self):
        target = 'session-' + SID
        first = self.begin(target, 'one')
        request = first(op='pull', state='idle')
        results = []
        with patch.dict(os.environ, dict(CODEX_THREAD_ID=OTHER)):
            args = Namespace(op='local', target=target, body='two')
            worker = threading.Thread(target=lambda: results.append(run(args, self.home)), daemon=True)
            worker.start()
            self.jobs.append((worker, results))
            for _ in range(80):
                if results or self.view(self.b)['messages']:
                    break
                time.sleep(.02)
            self.assertEqual([m['body'] for m in self.view(self.b)['messages']], ['two'])
            self.assertEqual(read_json(self.address)[target]['codex'], SID)
            first(op='result', id=request['id'], answer='1')
            for _ in range(120):
                cfg = read_json(self.address, {}).get(target, {})
                if cfg.get('codex') == OTHER:
                    break
                time.sleep(.02)
            self.assertEqual(cfg.get('codex'), OTHER)
            def second(**data):
                return _call(cfg, dict(codex=OTHER, dsh=target), **data)
            item = second(op='pull', state='idle')
            self.assertEqual(item['body'], 'two')
            second(op='result', id=item['id'], answer='2')
            self.assertEqual(self.finish(), [dict(status='complete')] * 2)
            self.assertEqual([m['body'] for m in self.view(self.b)['messages']], ['two', '2'])

    def test_dead_route_after_repair(self):
        target = 'session-' + SID
        write_json(self.address, {target: dict(port=1234, token='old', expires=time.time() + 600)})
        call = self.begin(target, 'latest')
        for _ in range(70):
            if read_json(self.address, {}).get(target, {}).get('token') != 'old':
                break
            time.sleep(.02)
        self.assertNotEqual(read_json(self.address)[target]['token'], 'old')
        cfg = read_json(self.address)[target]
        _call(cfg, dict(codex=SID, dsh=target), op='pull', state='closed')
        self.assertEqual(self.finish(), [dict(status='waiting_confirmation')])

    def test_disconnect_and_recreate(self):
        route = self.begin('session-' + SID, 'old')
        self.assertEqual(route(op='pull', state='idle')['body'], 'old')
        old = next(p for p in self.view()['pairs'] if p['codex'] == self.a and p['dsh'] == self.x)
        self.drop(old['id'])
        self.add(self.a, self.x)
        self.assertEqual(self.finish(), [dict(error='revoked')])
        self.assertEqual(self.view(self.a)['messages'], [])
        self.assertNotIn(old['id'], [r['id'] for r in self.view()['pairs']])

    def test_closed_and_expired(self):
        first = self.begin('session-' + SID, 'waiting')
        first(op='pull', state='closed')
        self.assertEqual(self.finish(), [dict(status='waiting_confirmation')])
        self.assertEqual(self.view()['pairs'][0]['status'], 'waiting_confirmation')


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
