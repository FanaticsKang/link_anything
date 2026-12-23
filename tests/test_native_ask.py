"""原生问答使用临时目录与独立 CLI 进程，模拟运行时身份，不调用实际模型。"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from link import cli, sessions, native_ask
from link.ported import write_json
from link.store import Store


class TestNativeAsk(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name).resolve()
        self.store = Store(self.cwd / '咨询 数据')
        project = {'project_id': 'p', 'root': str(self.cwd), 'name': '测试'}
        write_json(self.store.root / 'cli_projects.json', {'p': project})
        self.caller = self.join('codex', 'projection')
        self.first = self.join('claude', 'calibration', 'V1')
        self.second = self.join('dsh', 'calibration', 'V2')

    def join(self, runtime, sid, version=''):
        ticket = sessions.issue_join(self.store, 'p', runtime)
        env = {sessions.SESSION_ENV[runtime]: sid}
        agent_id = sessions.join_session(self.store, ticket, env, self.cwd)['agent_id']
        if version:
            sessions.update_session(self.store, agent_id, name='标定', description=version,
                                    capabilities=['extrinsics'], role='serving',
                                    revision=uuid.uuid4().hex)
        return agent_id

    def question(self, **kw):
        return native_ask.ask(self.store, self.caller, 'extrinsics', '坐标？', to=self.first, **kw)

    def test_targeted_ask_with_same_cap(self):
        candidates = native_ask.discover(self.store, self.caller, 'EXTRINSICS')
        self.assertEqual({c['description'] for c in candidates}, {'V1', 'V2'})
        result = native_ask.ask(self.store, self.caller, 'extrinsics', '方向？')
        self.assertEqual(result['status'], 'ambiguous')
        self.assertEqual(result['candidates'], candidates)
        self.assertEqual(native_ask.summary(self.store), [])
        sent = self.question()
        self.assertEqual(sent['status'], 'pending')
        self.assertTrue(native_ask.pending(self.store, self.first))
        self.assertIsNone(native_ask.take_one(self.store, self.second))
        question = native_ask.take_one(self.store, self.first)
        self.assertEqual(question['id'], sent['id'])
        with self.assertRaises(ValueError):
            native_ask.answer(self.store, self.second, sent['id'], '误答')
        with self.assertRaises(ValueError):
            native_ask.ask(self.store, self.first, 'extrinsics', '转问', to=self.second)

    def test_single_claim_and_followup(self):
        first = self.question()
        other = self.question()
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = [pool.submit(native_ask.take_one, self.store, self.first) for _ in range(4)]
        self.assertEqual([j.result()['id'] for j in jobs if j.result()], [first['id']])
        self.assertFalse(native_ask.pending(self.store, self.first))
        claimed = native_ask.records(self.store)[0]
        self.assertGreaterEqual(claimed.get('claimed_at', 0), claimed['ts'])
        native_ask.answer(self.store, self.first, first['id'], '雷达到相机')
        self.assertEqual(native_ask.take_one(self.store, self.first)['id'], other['id'])
        second = self.question(conversation=first['conversation_id'])
        self.assertEqual(second['conversation_id'], first['conversation_id'])
        self.assertNotEqual(second['id'], first['id'])
        self.assertNotEqual(second['ask'], first['ask'])
        with self.assertRaises(ValueError):
            native_ask.ask(self.store, self.caller, 'extrinsics', '追问', to=self.second,
                           conversation=first['conversation_id'])
        sessions.update_session(self.store, self.first, revision=uuid.uuid4().hex)
        with self.assertRaises(ValueError):
            self.question(conversation=first['conversation_id'])
        with self.assertRaises(ValueError):
            native_ask.answer(self.store, self.first, other['id'], '迟到')

    def test_late_reply_once(self):
        sent = self.question(timeout=0.01)
        self.assertEqual(sent['status'], 'pending')
        native_ask.take_one(self.store, self.first)
        native_ask.answer(self.store, self.first, sent['id'], '第一行\n第二行')
        with self.assertRaises(ValueError):
            native_ask.answer(self.store, self.first, sent['id'], '重放')
        stranger = self.join('codex', 'other')
        with self.assertRaises(ValueError):
            native_ask.collect(self.store, stranger, sent['ask'])
        received = native_ask.collect(self.store, self.caller, sent['ask'])
        self.assertEqual(received['answer'], '第一行\n第二行')
        self.assertEqual(received['reply_to'], sent['id'])
        again = native_ask.collect(self.store, self.caller, sent['ask'])
        self.assertEqual(again['status'], 'collected')
        self.assertNotIn('answer', again)

    def test_interrupt_processing_only_and_revoke(self):
        first, second = self.question(), self.question()
        native_ask.take_one(self.store, self.first)
        native_ask.interrupt(self.store)
        interrupted = native_ask.collect(self.store, self.caller, first['ask'])
        self.assertEqual(interrupted['status'], 'failed')
        self.assertTrue(native_ask.pending(self.store, self.first))
        native_ask.interrupt(self.store, self.first)
        self.assertFalse(native_ask.pending(self.store, self.first))
        self.assertEqual(native_ask.collect(self.store, self.caller, second['ask'])['status'], 'failed')

    def test_remote_followup_and_filtered_fields(self):
        card = dict(agent_id='remote', owner_id='bob', name='海外车型', description='V3',
                    revision='r1', availability='ready', capabilities=['remote'])
        state = {'connected': True, 'user_id': 'alice', 'url': 'https://example.test'}
        with mock.patch('link.peers.directory', return_value=[card]), \
                mock.patch('link.peers.state', return_value=state):
            first = native_ask.ask(self.store, self.caller, 'remote', '方向？')
            rec, = native_ask.records(self.store)
            self.assertEqual(rec['status'], 'sending')
            self.assertEqual(rec['remote_user'], 'bob')
            self.assertEqual(rec['center_url'], state['url'])
            self.assertTrue(rec['reply_id'])
            self.assertNotIn('reply_id', native_ask.summary(self.store)[0])
            card['revision'] = 'r2'
            with self.assertRaises(ValueError):
                native_ask.ask(self.store, self.caller, 'remote', '单位？',
                               conversation=first['conversation_id'])

    def test_incoming_authorization_and_redaction(self):
        sessions.update_session(self.store, self.first, users=['alice'])
        rec = dict(direction='incoming', agent_id=self.first, caller='alice', remote_user='alice',
                   revision=sessions.get_session(self.store, self.first)['revision'],
                   user_id='bob', center_url='https://example.test', id='q1', ask='a1',
                   conversation_id='conv1', ticket='sensitive', reply_id='private', ts=1,
                   cap='extrinsics', body='Question', status='queued', answer='')
        native_ask.save(self.store, rec)
        native_ask.save(self.store, rec)
        self.assertEqual(len(native_ask.summary(self.store)), 1)
        state = {'connected': False, 'user_id': 'bob', 'url': rec['center_url']}
        with mock.patch('link.peers.state', return_value=state):
            self.assertIsNone(native_ask.take_one(self.store, self.first))
            state['connected'] = True
            q = native_ask.take_one(self.store, self.first)
            self.assertEqual(q['body'], 'Question')
            self.assertNotIn('ticket', q)
            self.assertNotIn('ticket', native_ask.summary(self.store)[0])
            sessions.update_session(self.store, self.first, users=[])
            with self.assertRaises(ValueError):
                native_ask.answer(self.store, self.first, q['id'], 'Do not send')

    def run_cli(self, runtime, sid, *args, body=''):
        env = os.environ.copy()
        env.update({sessions.SESSION_ENV[runtime]: sid, 'PYTHONIOENCODING': 'cp1252'})
        cmd = [sys.executable, '-B', cli.SELF, '--data-root', str(self.store.root), *args, '--json']
        result = subprocess.run(cmd, input=body.encode('utf-8'), capture_output=True, cwd=self.cwd,
                                env=env, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.decode('utf-8'))

    def test_paired_cli(self):
        sent = self.run_cli('codex', 'projection', 'ask', 'extrinsics', '--to', self.first,
                            '--body', '-', '--timeout', '0', body='中文\n问题')
        question = self.run_cli('claude', 'calibration', 'take')
        self.assertEqual(question['body'], '中文\n问题')
        self.run_cli('claude', 'calibration', 'answer', question['id'], '--body', '-', body='中文\n答案')
        result = self.run_cli('codex', 'projection', 'collect', sent['ask'])
        self.assertEqual(result['answer'], '中文\n答案')

    def test_absolute_join_command(self):
        from link import native_cli
        self.assertIn(str(self.store.root.resolve()).replace('\\', '/'),
                      native_cli.prefix(self.store, 'claude'))
        self.assertIn('--data-root', native_cli.prefix(self.store, 'dsh'))
        self.assertTrue(native_cli.prefix(self.store, 'codex').startswith('& '))
        env = os.environ.copy()
        env['DSH_SESSION_ID'] = 'external-test'
        ticket = sessions.issue_join(self.store, 'p', 'dsh')
        cmd = [sys.executable, '-B', cli.SELF, '--data-root', str(self.store.root), 'join', ticket]
        result = subprocess.run(cmd, env=env, cwd=self.cwd, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        text = result.stdout.decode('utf-8')
        for command in ('discover', 'ask', 'answer', 'take', 'watch', 'collect', 'leave'):
            self.assertIn(command, text)
        self.assertNotIn(ticket, text)
        self.assertNotIn('external-test', text)

    def test_leave_frees_claim_for_next_caller(self):
        sent = self.question()
        native_ask.take_one(self.store, self.first)
        other = self.join('codex', 'other')
        second = native_ask.ask(self.store, other, 'extrinsics', '单位？', to=self.first)
        sessions.leave_session(self.store, self.caller)
        with self.assertRaises(ValueError):
            native_ask.answer(self.store, self.first, sent['id'], 'old')
        self.assertEqual(native_ask.take_one(self.store, self.first)['id'], second['id'])
        self.assertEqual(native_ask.summary(self.store)[0]['status'], 'failed')

    def test_ask_waits_for_answer(self):
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(self.question, timeout=10)
            for _ in range(100):
                q = native_ask.take_one(self.store, self.first)
                if q:
                    break
                time.sleep(0.02)
            self.assertIsNotNone(q)
            native_ask.answer(self.store, self.first, q['id'], '回答')
            self.assertEqual(result.result()['answer'], '回答')
        self.assertEqual(len(native_ask.summary(self.store)), 1)

    def test_first_ask_requires_rediscovery_after_identity_change(self):
        card = dict(agent_id='remote', owner_id='bob', name='标定', description='V3',
                    revision='r1', availability='ready', capabilities=['axis'])
        state = {'connected': True, 'user_id': 'alice', 'url': 'https://example.test'}
        with mock.patch('link.peers.directory', return_value=[card]), \
                mock.patch('link.peers.state', return_value=state):
            self.assertEqual(native_ask.discover(self.store, self.caller, 'axis'), [card])
            for source, change in [(card, {'owner_id': 'carol'}), (card, {'revision': 'r2'}),
                                   (state, {'user_id': 'eve'}), (state, {'url': 'https://other.test'})]:
                with self.subTest(change=change), mock.patch.dict(source, change), \
                        self.assertRaisesRegex(ValueError, 'discover'):
                    native_ask.ask(self.store, self.caller, 'axis', '方向？', to='remote')
            self.assertEqual(native_ask.records(self.store), [])
            card.update(owner_id='carol', revision='r2')
            native_ask.discover(self.store, self.caller, 'axis')
            native_ask.ask(self.store, self.caller, 'axis', '方向？', to='remote')
            sent, = native_ask.records(self.store)
            self.assertEqual((sent['remote_user'], sent['revision']), ('carol', 'r2'))

    def test_discovery_persists_per_caller_and_only_updates_matches(self):
        from link import peers

        card = dict(agent_id='remote', owner_id='bob', name='标定', description='V3',
                    revision='r1', availability='ready', capabilities=['axis'])
        peers.configure(self.store, 'https://example.test', 'x' * 43)
        settings = peers.config(self.store)
        peers.update(self.store, settings, 'alice', [card])
        self.assertEqual(self.run_cli('codex', 'projection', 'discover', 'axis'), [card])
        changed = card | {'owner_id': 'carol'}
        other = card | {'agent_id': 'other', 'capabilities': ['units']}
        peers.update(self.store, settings, 'alice', [changed, other])
        self.assertEqual(native_ask.discover(self.store, self.caller, 'units'), [other])
        stranger = self.join('codex', 'other')
        native_ask.ask(self.store, stranger, 'axis', '直接提问', to='remote')
        native_ask.discover(self.store, stranger, 'axis')
        with self.assertRaisesRegex(ValueError, 'discover'):
            native_ask.ask(self.store, self.caller, 'axis', '禁止改投', to='remote')
        sent, = native_ask.records(self.store)
        self.assertEqual(sent['caller'], stranger)

    def test_duplicate_discovered_id_cannot_silently_switch_to_remote(self):
        card = dict(agent_id=self.first, owner_id='bob', name='标定', description='V3',
                    revision='r1', availability='ready', capabilities=['extrinsics'])
        state = {'connected': True, 'user_id': 'alice', 'url': 'https://example.test'}
        with mock.patch('link.peers.directory', return_value=[card]), \
                mock.patch('link.peers.state', return_value=state):
            native_ask.discover(self.store, self.caller, 'extrinsics')
            sessions.set_role(self.store, self.first, 'private')
            with self.assertRaisesRegex(ValueError, 'discover'):
                self.question()
            self.assertEqual(native_ask.records(self.store), [])

    def test_ambiguous_candidates_pin_remote_identity(self):
        card = dict(agent_id='remote', owner_id='bob', name='标定', description='V3',
                    revision='r1', availability='ready', capabilities=['extrinsics'])
        state = {'connected': True, 'user_id': 'alice', 'url': 'https://example.test'}
        with mock.patch('link.peers.directory', return_value=[card]), \
                mock.patch('link.peers.state', return_value=state):
            answer = native_ask.ask(self.store, self.caller, 'extrinsics', '方向？')
            self.assertEqual(answer['status'], 'ambiguous')
            card['owner_id'] = 'carol'
            with self.assertRaisesRegex(ValueError, 'discover'):
                native_ask.ask(self.store, self.caller, 'extrinsics', '方向？', to='remote')
            self.assertEqual(native_ask.records(self.store), [])
