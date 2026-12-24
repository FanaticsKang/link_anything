"""用可控终端验证原会话互斥、切换、恢复和输入代次。"""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import patch

from link import providers, sessions, workspace
from link.ported import write_json


class TestProviderSwitch(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': temp.name, 'CODEX_HOME': temp.name}))
        for name in ('', 'work.'):
            env = dict(ANTHROPIC_BASE_URL='https://example.invalid/' + name,
                       ANTHROPIC_MODEL='claude-' + name + 'test', ANTHROPIC_AUTH_TOKEN='secret-' + name)
            write_json(self.root / (name + 'settings.json'), {'env': env})
        self.targets = providers.catalog('claude')
        self.server = SimpleNamespace(store=SimpleNamespace(root=self.root / 'data'))
        workspace.init(self.server)
        self.manager = self.server.terminals
        self.addCleanup(self.manager.shutdown)
        self.sid = str(uuid.uuid4())
        self.events = []
        self.reject = set()
        self.enterContext(patch('link.terminal.launch_argv', return_value=['claude.exe']))
        self.enterContext(patch('link.terminal._spawn', side_effect=self.spawn))
        pid = workspace.add_project(self.server.store, str(self.root))['project_id']
        self.options = dict(runtime='claude', project_id=pid, client_id='me', cols=90, rows=30)
        info = self.call('open', **self.options)
        self.tid = info['terminal_id']
        self.params = dict(terminal_id=self.tid, client_id='me', generation=0, seq=0, confirmed=True,
                           request_id=uuid.uuid4().hex, choice=self.targets[1])
        self.assertTrue(self.manager.info(self.tid)['verified'])

    def call(self, route, **params):
        return workspace.handle(self.server, '/api/terminal/' + route, params)

    def spawn(self, root, argv, cols, rows, env):
        if self.events:
            self.assertTrue(self.events[-1].is_set())
            self.assertEqual(argv[argv.index('--resume') + 1], self.sid)
        stop = threading.Event()
        self.events.append(stop)
        self.folder = Path(argv[argv.index('--plugin-dir') + 1])
        selected = self.targets[int('--settings' in argv)]
        self.record = dict(session_id=self.sid, source='resume' if '--resume' in argv else 'startup',
                           model=selected['model'], route=selected['route'], busy=False)
        if len(self.events) in self.reject:
            self.record['session_id'] = str(uuid.uuid4())
            stop.set()
        write_json(self.folder / 'status.json', self.record)
        pty = SimpleNamespace(pid=len(self.events), read=lambda blocking: stop.wait(6) and '',
                              write=lambda data: stop.set() if data == '\x04' else None,
                              iseof=stop.is_set, isalive=lambda: not stop.is_set(), cancel_io=stop.set)
        self.addCleanup(stop.set)
        return pty, None

    def result(self, state=None):
        deadline = time.monotonic() + 6
        while True:
            item = self.manager.info(self.tid)
            if item['switch_state'] == state or not item['switching']:
                return item
            self.assertLess(time.monotonic(), deadline, item)
            time.sleep(.02)

    def test_switch_and_rollback(self):
        self.reject.add(2)
        self.call('switch', **self.params)
        item = self.result()
        self.assertEqual(item['switch_state'], 'restored', item)
        self.assertEqual(item['selection']['id'], 'default')
        self.assertEqual(len(self.events), 3)
        self.call('switch', **self.params)
        self.assertEqual(len(self.events), 3)
        with self.assertRaises(RuntimeError):
            self.manager.write(self.tid, 'stale', 1, 'me')
        self.call('switch', **dict(self.params, generation=item['generation'], request_id='again'))
        item = self.result()
        self.assertEqual(item['switch_state'], 'success', item)
        self.assertEqual(item['selection']['id'], 'settings:work')
        self.assertNotIn(self.sid, json.dumps(item))
        self.assertNotIn('secret-', json.dumps(item))
        self.events[-1].set()
        self.manager._get(self.tid).reader.join(1)
        info = self.call('restart', terminal_id=self.tid, client_id='me', cols=90, rows=30)
        self.assertEqual(info['selection']['id'], 'settings:work')

    def test_conflicts(self):
        with self.assertRaises(PermissionError):
            self.call('switch', **dict(self.params, client_id='other'))
        for key in ('generation', 'seq'):
            with self.assertRaises(RuntimeError):
                self.call('switch', **dict(self.params, **{key: 1}))
        write_json(self.folder / 'status.json', dict(self.record, busy=True))
        self.call('switch', **self.params)
        self.assertEqual(self.result('waiting')['switch_state'], 'waiting')
        with self.assertRaises(RuntimeError):
            self.manager.write(self.tid, 'unsafe', 1, 'me')
        with self.assertRaises(RuntimeError):
            self.call('close', terminal_id=self.tid)
        self.call('switch', **dict(self.params, action='cancel'))
        self.assertFalse(self.result()['switching'])
        self.assertFalse(self.events[0].is_set())

    def test_retry_original(self):
        self.reject.update((2, 3))
        self.call('switch', **self.params)
        item = self.result('recovery_failed')
        self.assertEqual(item['switch_state'], 'recovery_failed')
        with self.assertRaises(ValueError):
            self.call('resume', **self.options, resume_id=self.sid)
        self.call('switch', **dict(self.params, action='retry', request_id='retry', generation=item['generation']))
        self.assertEqual(self.result()['switch_state'], 'restored')
        self.assertEqual(len(self.events), 4)

    def test_private_binding(self):
        store = self.server.store
        ticket = sessions.issue_join(store, self.options['project_id'], 'claude', self.tid)
        agent = sessions.join_session(store, ticket, dict(CLAUDE_CODE_SESSION_ID=self.sid,
                                      LINK_TERMINAL_ID=self.tid), self.root)
        self.call('switch', **self.params)
        workspace.reap(self.server)
        self.assertEqual(self.result()['switch_state'], 'success')
        workspace.reap(self.server)
        self.assertEqual(sessions.native_id(store, agent['agent_id']), self.sid)

    def test_stale_close_does_not_release_binding(self):
        store = self.server.store
        ticket = sessions.issue_join(store, self.options['project_id'], 'claude', self.tid)
        agent = sessions.join_session(store, ticket, dict(CLAUDE_CODE_SESSION_ID=self.sid,
                                      LINK_TERMINAL_ID=self.tid), self.root)
        self.call('switch', **self.params)
        item = self.result()
        self.assertEqual(item['switch_state'], 'success')
        for stale in ({}, {'generation': 0}):
            with self.assertRaises(RuntimeError):
                self.call('close', terminal_id=self.tid, **stale)
            self.assertEqual(sessions.native_id(store, agent['agent_id']), self.sid)
            self.assertEqual(self.manager.info(self.tid)['pid'], item['pid'])
        self.events[-1].set()
        self.call('close', terminal_id=self.tid, generation=item['generation'])
        self.assertIsNone(sessions.get_session(store, agent['agent_id']))

    def test_codex_keeps_running(self):
        from link.provider_switch import ProviderSession
        p = ProviderSession(None, self.root, 'codex', 100, 30, None)
        self.addCleanup(p.cleanup)
        p.selection = dict(providers.catalog('codex')[0], model='test')
        p.sid, p.verified = self.sid, True
        item = self.manager._get(self.tid)
        item.provider.cleanup()
        item.provider = p
        with self.assertRaisesRegex(RuntimeError, '原供应商'):
            self.call('switch', **dict(self.params, choice={'id': 'provider:other'}))
        self.assertFalse(self.events[0].is_set())
        with patch('link.providers.codex_status', return_value={'session_id': self.sid}):
            p.observe_codex('\x1b]7501;state=working:app=codex\x1b\\')
            self.assertTrue(p.report()['busy'])
            p.observe_codex('\x1b]7501;state=done:app=codex\x1b\\')
            self.assertFalse(p.report()['busy'])

    def test_dsh_changed_endpoint_and_rejection(self):
        from link.provider_switch import ProviderSession
        entries = [dict(id=name, label=name, provider=name, model='common', models=['common'], stamp=name)
                   for name in ('one', 'two')]
        p = ProviderSession(None, self.root, 'dsh', 100, 30, None)
        self.addCleanup(p.cleanup)
        p.selection, p.dsh_choices = entries[0], entries
        p.sid, p.verified = self.sid, True
        item = self.manager._get(self.tid)
        item.provider.cleanup()
        item.provider = p
        status = dict(session_id=self.sid, provider='one', model='common', reasoning_effort='high',
                      models={'one': ['common'], 'two': ['common']}, busy=False)
        write_json(p.folder / 'status.json', status)
        changed = dict(entries[1], stamp='moved')
        with patch('link.adapters.dsh_provider.catalog', return_value=[entries[0], changed]), \
                patch('link.adapters.dsh_provider.switch') as switch:
            self.call('switch', **dict(self.params, choice=changed))
            self.assertEqual(self.result()['switch_state'], 'failed')
            switch.assert_not_called()
        with patch('link.adapters.dsh_provider.catalog', return_value=entries), \
                patch('link.adapters.dsh_provider.switch', side_effect=RuntimeError('拒绝')) as switch:
            self.call('switch', **dict(self.params, choice=entries[1], request_id='second'))
            self.assertEqual(self.result('recovery_failed')['switch_state'], 'failed')
            self.assertEqual(switch.call_count, 1)

    def test_guard_and_no_history(self):
        store = self.server.store
        ticket = sessions.issue_join(store, self.options['project_id'], 'claude', self.tid)
        agent = sessions.join_session(store, ticket, dict(CLAUDE_CODE_SESSION_ID=self.sid,
                                      LINK_TERMINAL_ID=self.tid), self.root)
        with patch('link.native_ask.summary', return_value=[{'status': 'queued', 'caller': agent['agent_id']}]):
            with self.assertRaisesRegex(RuntimeError, '咨询'):
                self.call('switch', **self.params)
        write_json(self.folder / 'status.json', dict(self.record, resumable=False))
        with self.assertRaisesRegex(RuntimeError, '首轮'):
            self.call('switch', **self.params)
        self.assertFalse(self.events[0].is_set())

    def test_changed_original(self):
        write_json(self.root / 'settings.json', {'env': {'ANTHROPIC_BASE_URL': 'https://new.invalid'}})
        self.call('switch', **self.params)
        self.assertEqual(self.result()['switch_state'], 'failed')
        self.assertFalse(self.events[0].is_set())

    def test_recovery_keeps_host_marker(self):
        store = self.server.store
        ticket = sessions.issue_join(store, self.options['project_id'], 'claude', self.tid)
        agent = sessions.join_session(store, ticket, dict(CLAUDE_CODE_SESSION_ID=self.sid,
                                      LINK_TERMINAL_ID=self.tid), self.root)
        self.reject.update((2, 3))
        self.call('switch', **self.params)
        self.assertEqual(self.result('recovery_failed')['switch_state'], 'recovery_failed')
        workspace.recover_orphans(store)
        self.assertIsNotNone(sessions.get_session(store, agent['agent_id']))

    def test_changed_native_id_invalidates_restart(self):
        write_json(self.folder / 'status.json', dict(self.record, session_id=str(uuid.uuid4())))
        for _ in range(2):
            self.assertFalse(self.manager.info(self.tid)['verified'])
            self.manager.remember_session(self.tid, self.sid)
        self.events[0].set()
        self.manager._get(self.tid).reader.join(1)
        with self.assertRaisesRegex(ValueError, 'UUID'):
            self.call('restart', terminal_id=self.tid, client_id='me', cols=90, rows=30)

    def test_noop_cannot_replay(self):
        self.call('switch', **dict(self.params, choice=self.targets[0]))
        self.call('switch', **self.params)
        self.assertEqual(self.result()['pid'], 1)

    def test_exited_dsh_restores_by_uuid(self):
        from link import provider_switch
        item = self.manager._get(self.tid)
        item.provider.runtime = item.identity['runtime'] = 'dsh'
        item.provider.selection = dict(id='one', label='one', provider='one', model='common',
                                       models=['common'], stamp='old')
        self.events[0].set()
        item.reader.join(1)
        with patch.object(self.manager, 'start_process', side_effect=RuntimeError('已尝试恢复')) as start, \
                patch('link.adapters.dsh_provider.switch', side_effect=RuntimeError('进程已退出')):
            with self.assertRaisesRegex(RuntimeError, '已尝试恢复'):
                provider_switch._activate(self.manager, item, item.provider.selection, 'restored', '')
        self.assertEqual(start.call_args.args[-2:], (self.sid, item.provider.selection))
