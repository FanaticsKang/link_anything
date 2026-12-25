"""用独立进程检验结构化消息、所有权、授权、恢复和分支。"""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import patch

from link import provider_switch, providers, workspace
from link.adapters.provider_hook import claude_path
from link.ported import write_json


FIXTURE = Path(__file__).with_name('structured_fixture.py').resolve()


class StructuredCase(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temp)
        self.project = self.root / '本机 项目'
        self.project.mkdir()
        self.server = SimpleNamespace(store=SimpleNamespace(root=self.root / 'data'))
        workspace.init(self.server)
        self.addCleanup(workspace.close, self.server)
        self.pid = workspace.add_project(self.server.store, str(self.project))['project_id']
        self.enterContext(patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': temp, 'CODEX_HOME': temp,
                                                   'DSH_HOME': temp}))
        self.enterContext(patch('link.terminal.launch_argv',
                               side_effect=lambda runtime: [sys.executable, '-I', str(FIXTURE), runtime]))
        self.enterContext(patch('link.structured_dsh.launch_argv', return_value=[
            sys.executable, '-I', str(FIXTURE), 'dsh', '--profile', 'acp']))
        self.enterContext(patch('link.adapters.dsh_provider.catalog', return_value=[
            dict(id='glm', provider='glm', label='GLM', model='test', stamp='ok', models=['test', 'next'])]))
        from link import structured
        self.backend = structured
        self.addCleanup(structured.close, self.server)

    def call(self, action, **params):
        return self.backend.handle(self.server, dict({'client_id': 'me', 'action': action}, **params))

    def open(self, runtime='codex', **params):
        state = self.call('open', runtime=runtime, project_id=self.pid, **params)
        self.current = {key: state[key] for key in ('chat_id', 'sid', 'generation')}
        return state

    def change(self, action, **params):
        return self.call(action, **dict(self.current, **params))

    def wait_for(self, *statuses):
        deadline = time.monotonic() + 5
        while True:
            state = self.change('read')
            if state['status'] in statuses:
                return state
            self.assertFalse(state['exited'], state)
            self.assertLess(time.monotonic(), deadline, state)
            time.sleep(.01)

    def test_identity_ownership_and_single_writer(self):
        with self.assertRaises(KeyError):
            self.call('open', project_id='missing', runtime='codex')
        for params in [dict(resume_id='broken'), dict(choice={'id': 'fake'}), dict(client_id='')]:
            with self.assertRaises(ValueError):
                self.open(**params)
        first = self.open(request_id='open', argv=['missing.exe'])
        self.assertEqual(first['chat_id'], self.open(request_id='open')['chat_id'])
        self.assertEqual([], self.call('list', client_id='other')['chats'])
        self.assertNotIn('turns', self.call('list')['chats'][0])
        with self.assertRaises(PermissionError):
            self.change('read', client_id='other')
        with self.assertRaises(RuntimeError):
            self.change('send', generation=1, request_id='stale', text='no')
        with self.assertRaises((RuntimeError, ValueError)):
            self.open(resume_id=first['sid'])
        self.assertTrue(self.backend.in_use(self.server, 'codex', first['sid']))
        self.change('close')
        self.assertFalse(self.backend.in_use(self.server, 'codex', first['sid']))
        with self.assertRaises(KeyError):
            self.change('read')

    def test_resume_rejects_unknown_or_mismatching_identity_and_folder(self):
        for failure in ('empty', 'id', 'cwd'):
            with self.subTest(failure=failure), patch.dict(os.environ, TEST_CLI_FAILURE=failure):
                sid = str(uuid.uuid4())
                with self.assertRaises(RuntimeError):
                    self.open(resume_id=sid)
                self.assertFalse(self.backend.in_use(self.server, 'codex', sid))
        self.assertEqual([], self.call('list')['chats'])

    def test_resume_malformed_id_cannot_start_new_session(self):
        for value in (False, 0, [], {}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.open(resume_id=value)

    def test_pending_open_reserves_id_without_blocking_other_terminals(self):
        sid = str(uuid.uuid4())
        results = []
        with patch.dict(os.environ, TEST_CLI_FAILURE='slow'):
            worker = threading.Thread(target=lambda: results.append(self.open(resume_id=sid, request_id='opening')))
            worker.start()
            try:
                deadline = time.monotonic() + 5
                while not (self.project / 'waiting').exists():
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.01)
                self.assertTrue(self.backend.in_use(self.server, 'codex', sid))
                self.assertFalse(self.server.workspace_lock.locked())
                self.assertEqual(['opening'], self.call('list').get('opening'))
                self.assertEqual([], self.call('list', client_id='other').get('opening'))
                with self.assertRaises(RuntimeError):
                    self.open(resume_id=sid, client_id='other')
            finally:
                (self.project / 'release').touch()
                worker.join(6)
        self.assertEqual([sid], [result['sid'] for result in results])
        self.assertEqual('opening', results[0]['open_request'])
        self.assertEqual([], self.call('list')['opening'])
        self.assertEqual('opening', self.call('list')['chats'][0]['open_request'])
        self.backend.close(self.server)
        self.assertFalse(self.backend.in_use(self.server, 'codex', sid))
        with self.assertRaises(RuntimeError):
            self.open()

    def test_late_completion_cannot_end_new_turn(self):
        self.open()
        self.change('send', text='first', request_id='one')
        self.wait_for('completed')
        self.change('send', text='late', request_id='two')
        deadline = time.monotonic() + 3
        state = self.change('read')
        while state['busy'] and not state['capabilities']['interrupt']:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
            state = self.change('read')
        self.assertEqual('running', state['status'])
        self.change('interrupt')
        self.wait_for('interrupted')

    def test_early_echo_streaming_same_content_and_network_retry(self):
        self.open()
        for index in ('one', 'one', 'two'):
            self.change('send', text='你好', request_id=index)
            state = self.wait_for('completed')
        self.assertEqual(['你好', '好的！', '你好', '好的！'], [s['text'] for s in state['turns']])
        self.assertEqual(4, len({s['id'] for s in state['turns']}))
        self.assertEqual(7, state['usage']['input_tokens'])
        self.assertEqual(2000, state['usage']['context_window'])
        self.assertTrue(state['capabilities']['resume'])
        self.assertFalse(state['busy'])

    def test_late_compaction_completion_does_not_end_next_turn(self):
        self.open()
        self.change('send', request_id='first', text='hi')
        self.wait_for('completed')
        self.change('send', request_id='compact', text='/compact')
        self.wait_for('completed')
        self.change('send', request_id='next', text='late_compact')
        deadline = time.monotonic() + 3
        state = self.change('read')
        while state['busy'] and not state['capabilities']['interrupt']:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
            state = self.change('read')
        self.assertEqual('running', state['status'])
        self.change('interrupt')
        self.wait_for('interrupted')

    def test_refused_interrupt_preserves_authorization_and_question(self):
        write_json(self.root / 'settings.json', dict(model='claude-test'))
        target = providers.catalog('claude')[0]
        cases = [('codex', 'permission'), ('codex', 'question'), ('claude', 'permission')]
        for runtime, kind in cases:
            with self.subTest(runtime=runtime, kind=kind), patch.dict(
                    os.environ, TEST_CLI_FAILURE='reject', TEST_ROUTE=target['route']):
                self.open(runtime)
                self.change('send', request_id='first', text=kind)
                card = self.wait_for(kind)['card']
                self.change('interrupt')
                state = self.wait_for(kind, 'running')
                self.assertEqual(card, state['card'])
                self.assertEqual(kind, state['status'])
                if kind == 'question':
                    self.change('answer', card_id=card['id'], answers={'q': ['1']})
                else:
                    option = 'allow' if runtime == 'claude' else 'decline'
                    self.change('answer', card_id=card['id'], option_id=option)
                self.wait_for('completed')
                self.change('close')

    def test_delayed_interrupt_error_belongs_to_old_turn(self):
        with patch.dict(os.environ, TEST_CLI_FAILURE='delayed_reject'):
            self.open()
        for rid in ('first', 'second'):
            self.change('send', request_id=rid, text='permission')
            card = self.wait_for('permission')['card']
            self.change('interrupt')
            if rid == 'first':
                self.wait_for('interrupted')
        deadline = time.monotonic() + 2
        state = self.change('read')
        while state['turns'][-1]['role'] != 'progress':
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
            state = self.change('read')
        self.assertEqual('interrupting', state['status'])
        self.assertEqual(card, state['card'])
        with self.assertRaises(RuntimeError):
            self.change('answer', card_id=card['id'], option_id='decline')

    def test_unmapped_permission_requires_stopping_before_transfer(self):
        self.open()
        self.change('send', request_id='unknown', text='unknown')
        card = self.wait_for('permission')['card']
        self.assertFalse(card['options'])
        self.assertIn('停止本轮', card['title'])

    def test_approval_requires_command_network_target_or_file_scope(self):
        from link import structured_codex
        from link.structured_stream import Stream
        for kind, fields, item, scope in [
            ('commandExecution', {}, {}, ''),
            ('commandExecution', {'command': '   '}, {}, ''),
            ('commandExecution', {}, {'command': None}, ''),
            ('commandExecution', {'networkApprovalContext': {'protocol': 'https'}}, {}, ''),
            ('commandExecution', {'networkApprovalContext': {'host': 'example.org', 'protocol': 'https'}},
             {}, 'example.org'),
            ('commandExecution', {}, {'command': 'echo ok'}, 'echo ok'),
            ('fileChange', {}, {}, ''),
            ('fileChange', {}, {'changes': []}, ''),
            ('fileChange', {'grantRoot': 'C:/test/src'}, {}, 'C:/test/src'),
            ('fileChange', {}, {'changes': [{'path': 'src/main.py', 'diff': '+ok'}]}, 'src/main.py'),
        ]:
            with self.subTest(kind=kind, fields=fields, item=item):
                stream = Stream('codex', self.project, dict(provider='test', model='test'), structured_codex)
                self.addCleanup(stream.stop)
                stream.sid, stream.status = 'thread', 'running'
                stream.finished_turns = set()
                if item:
                    structured_codex.receive(stream, dict(method='item/started', params=dict(
                        threadId='thread', item=dict(id='tool', type=kind, **item))))
                params = dict(threadId='thread', itemId='tool', cwd='C:/test', reason='pending operation',
                              availableDecisions=['accept', 'decline'], **fields)
                structured_codex.receive(stream, dict(method=f'item/{kind}/requestApproval', id=42, params=params))
                self.assertTrue(stream.outbox.empty())
                card = stream.cards[0][1]
                if scope:
                    self.assertIn(scope, card['text'])
                else:
                    with self.assertRaises(ValueError):
                        stream.answer(dict(card_id=card['id'], option_id='accept'))
                expected = ['accept', 'decline'] if scope else ['decline']
                self.assertEqual(expected, [opt['id'] for opt in card['options']])
                stream.answer(dict(card_id=card['id'], option_id='decline'))
                self.assertEqual({'id': 42, 'result': {'decision': 'decline'}}, stream.outbox.get_nowait())

    def test_scoped_approval_tool_and_question(self):
        self.open()
        self.change('send', request_id='p', text='permission')
        card = self.wait_for('permission')['card']
        self.assertNotIn('card', self.call('list')['chats'][0])
        self.assertIn('echo ok', card['text'])
        self.assertEqual(['accept', 'decline'], [opt['id'] for opt in card['options']])
        with self.assertRaises((ValueError, RuntimeError)):
            self.change('answer', card_id=card['id'], option_id='cancel')
        with self.assertRaises(RuntimeError):
            self.change('close', handoff=True)
        self.change('answer', card_id=card['id'], option_id='decline')
        with self.assertRaises(RuntimeError):
            self.change('answer', card_id=card['id'], option_id='accept')
        tool = self.wait_for('completed')['turns'][-1]
        self.assertEqual(('tool', 1, 'denied'), (tool['role'], tool['exit_code'], tool['output']))
        self.change('send', request_id='q', text='question')
        card = self.wait_for('question')['card']
        with self.assertRaises(ValueError):
            self.change('answer', card_id=card['id'], answers={'q': ['unknown']})
        option = card['questions'][0]['options'][1]['id']
        self.change('answer', card_id=card['id'], answers={'q': [option]})
        self.assertIsNone(self.wait_for('completed')['card'])

    def test_compaction_is_explicit_and_skips_unchanged_snapshots(self):
        state = self.open()
        self.assertNotIn('/compact', state['capabilities'].get('commands', []))
        self.change('send', text='first', request_id='first')
        state = self.wait_for('completed')
        self.assertIn('/compact', state['capabilities'].get('commands', []))
        revision = state['revision']
        self.assertEqual({'unchanged': True, 'revision': revision}, self.change('read', revision=revision))
        self.change('send', text='/compact', request_id='compact')
        state = self.wait_for('completed')
        self.assertGreater(state['revision'], revision)
        self.assertEqual(['user', 'agent', 'user', 'status'], [t['role'] for t in state['turns']])

    def test_replaced_card_and_scoped_network_permissions(self):
        self.open()
        self.change('send', text='replace', request_id='r')
        state = self.wait_for('permission')
        deadline = time.monotonic() + 2
        while state['turns'][-1]['role'] != 'progress':
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
            state = self.change('read')
        self.assertIn('replacement', state['card']['text'])
        self.assertEqual(['decline'], [o['id'] for o in state['card']['options']])
        self.change('answer', card_id=state['card']['id'], option_id='decline')
        self.wait_for('completed')
        self.change('send', text='access', request_id='a')
        card = self.wait_for('permission')['card']
        self.assertIn('network', card['text'])
        self.assertEqual(['accept', 'decline'], [o['id'] for o in card['options']])
        self.change('answer', card_id=card['id'], option_id='accept')
        self.wait_for('completed')

    def test_interrupt_steer_and_unexpected_exit(self):
        self.open()
        self.change('send', request_id='s', text='wait')
        deadline = time.monotonic() + 3
        while not self.change('read')['capabilities']['steer']:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        with self.assertRaises(RuntimeError):
            self.change('send', request_id='s2', text='again')
        self.change('steer', request_id='s3', text='direction')
        self.change('interrupt')
        self.wait_for('interrupted')
        with self.assertRaises(RuntimeError):
            self.change('interrupt')
        self.change('send', request_id='bad', text='bad')
        failed = self.wait_for('failed')
        self.assertNotIn('PRIVATE_ERROR', json.dumps(failed))
        self.assertFalse(failed['exited'])
        self.change('send', request_id='exit', text='exit')
        state = self.wait_for('failed')
        self.assertTrue(state['exited'])
        self.assertFalse(state['busy'])
        self.assertFalse(self.backend.in_use(self.server, 'codex', state['sid']))

    def test_profile_validation_plan_image_and_effort(self):
        path = self.root / 'example.config.toml'
        path.write_text('model_provider="example"\nmodel="custom"\n[model_providers.example]\n'
                        'name="example"\nbase_url="http://localhost:1"\nenv_key="PRIVATE_KEY"\n', encoding='utf-8')
        target = next(c for c in providers.catalog('codex') if c['id'] == 'profile:example')
        state = self.open(choice=target)
        self.assertTrue(state['capabilities']['plan'])
        self.assertEqual('example', state['provider'])
        self.assertNotIn('PRIVATE_KEY', json.dumps(state))
        with self.assertRaises(ValueError):
            self.change('send', request_id='s', images=[dict(mime='image/png', data='!')], text='plan')
        self.change('send', request_id='p', text='plan', effort='high', plan=True,
                    images=[dict(mime='image/png', data='iVBORw0KGgo=')])
        self.assertNotIn('iVBOR', json.dumps(self.wait_for('completed')))

    def test_fork_rewind_confirmation_and_no_silent_replacement(self):
        sid = str(uuid.uuid4())
        first = self.open(resume_id=sid)
        self.assertEqual(sid, first['sid'])
        self.assertEqual(['1', '2'], [t['text'] for t in first['turns']])
        preview = self.change('rewind', count=1)['preview']
        self.assertEqual(1, preview['count'])
        self.assertEqual(['2'], preview.get('messages'))
        with self.assertRaises((ValueError, RuntimeError)):
            self.change('rewind', count=2, confirm=preview['token'])
        self.assertEqual(sid, self.change('read')['sid'])
        state = self.change('rewind', count=1, confirm=preview['token'])
        self.assertNotEqual(sid, state['sid'])
        self.assertEqual(['1'], [t['text'] for t in state['turns']])
        with self.assertRaises(RuntimeError):
            self.change('send', request_id='stale', text='old generation')
        self.current.update(sid=state['sid'], generation=state['generation'])
        branch = self.change('fork', request_id='branch')
        self.assertNotEqual(state['sid'], branch['sid'])
        self.assertEqual(sid, self.open(resume_id=sid)['sid'])

    def test_rewind_refuses_untrimmed_fork(self):
        original = self.open(resume_id=str(uuid.uuid4()))
        preview = self.change('rewind', count=1)['preview']
        with patch.dict(os.environ, TEST_CLI_FAILURE='untrimmed'), self.assertRaises(RuntimeError):
            self.change('rewind', count=1, confirm=preview['token'])
        self.assertEqual(original['sid'], self.change('read')['sid'])

    def test_switch_reopens_original_on_failure(self):
        first = self.open(resume_id=str(uuid.uuid4()))
        old = first['selection']
        state = self.change('switch', request_id='switch', choice=dict(old, model='broken'))
        self.assertEqual(first['sid'], state['sid'])
        self.assertEqual('gpt-test', state['model'])
        self.assertTrue(state['error'])
        self.assertFalse(state['exited'])
        self.assertNotIn('PRIVATE_ERROR', json.dumps(state))

    def test_verified_choice_survives_switch_branch_and_normal_close(self):
        target = dict(providers.catalog('codex')[0], model='initial')
        first = self.open(resume_id=str(uuid.uuid4()), choice=target)
        state = self.change('switch', choice=dict(target, model='other'), request_id='switch')
        self.current.update(generation=state['generation'])
        branch = self.change('fork', request_id='branch')
        self.current.update(sid=branch['sid'], generation=branch['generation'])
        self.change('close')
        for sid in (first['sid'], branch['sid']):
            with self.subTest(sid=sid):
                self.assertEqual('other', self.open(resume_id=sid)['model'])
                self.change('close')

    def test_dsh_applied_switch_without_reply_requires_confirmed_rollback(self):
        for failure in ('lost_reply', 'restore_failed'):
            with self.subTest(failure=failure), patch.dict(os.environ, TEST_CLI_FAILURE=failure), patch(
                    'link.structured_dsh.CONFIG_TIMEOUT', new=.25, create=True):
                self.open('dsh')
                state = self.change('switch', request_id='switch', choice=dict(id='glm', model='next', stamp='ok'))
                self.current.update(generation=state['generation'])
                self.assertTrue(state['error'])
                if failure == 'restore_failed':
                    self.assertTrue(state['exited'])
                    with self.assertRaises(RuntimeError):
                        self.change('send', request_id='s', text='hello')
                else:
                    self.assertEqual('test', state['model'])
                    self.change('send', request_id='s', text='hello')
                    self.assertEqual('permission', self.wait_for('permission', 'failed')['status'])
                self.change('close')

    def test_dsh_late_route_mismatch_disables_writing(self):
        with patch.dict(os.environ, TEST_CLI_FAILURE='late_config'):
            self.open('dsh')
        self.change('send', request_id='a', text='hi')
        self.assertTrue(self.wait_for('permission', 'failed')['exited'])
        with self.assertRaises(RuntimeError):
            self.change('send', request_id='b', text='again')

    def test_dsh_effort_reply_with_changed_route_blocks_following_prompt(self):
        from link.structured_stream import Stream
        call = Stream.call

        def altered_reply(stream, method, params, **kwargs):
            result = call(stream, method, params, **kwargs)
            if method == 'session/new':
                result['configOptions'][1]['options'].append(dict(value='low'))
            elif method == 'session/set_config_option' and params['configId'] == 'reasoning_effort':
                result['configOptions'][0]['currentValue'] = '["glm","next"]'
                result['configOptions'][1]['currentValue'] = 'low'
            return result

        # 仅篡改配置回执，仍走实际的会话收发、进程退出与再次写入校验。
        with patch.object(Stream, 'call', altered_reply):
            self.open('dsh')
            with self.assertRaises(RuntimeError):
                self.change('send', request_id='wrong', text='first', effort='low')
        with self.assertRaises(RuntimeError):
            self.change('send', request_id='again', text='second')
        state = self.change('read')
        self.assertTrue(state['exited'])
        self.assertIn('供应商', state['error'])
        self.assertFalse(state['capabilities']['resume'])
        self.assertEqual(['first'], [row['text'] for row in state['turns']])

    def test_claude_default_handoff_switches_only_after_completed_turn(self):
        write_json(self.root / 'settings.json', dict(model='claude-test'))
        target = providers.catalog('claude')[0]
        with patch.dict(os.environ, TEST_ROUTE=target['route']):
            first = self.open('claude')
            with self.assertRaises(RuntimeError):
                self.change('close', handoff=True)
            self.change('send', request_id='z', text='test')
            card = self.wait_for('permission')['card']
            self.change('answer', card_id=card['id'], option_id='allow')
            self.assertTrue(self.wait_for('completed')['capabilities']['resume'])
            self.change('close', handoff=True)
            saved = provider_switch.saved(self.server.store.root, self.pid, 'claude', first['sid'])
            self.assertEqual(('default', 'claude-test'), (saved['id'], saved['model']))

    def test_claude_fork_has_separate_native_identity(self):
        write_json(self.root / 'settings.json', dict(model='claude-test'))
        target = providers.catalog('claude')[0]
        with patch.dict(os.environ, TEST_ROUTE=target['route']):
            first = self.open('claude')
            self.change('send', request_id='z', text='test')
            card = self.wait_for('permission')['card']
            self.change('answer', card_id=card['id'], option_id='allow')
            self.wait_for('completed')
            path = claude_path(self.project, first['sid'])
            path.parent.mkdir(parents=True)
            item = dict(uuid='user', type='user', sessionId=first['sid'], cwd=str(self.project),
                        message=dict(role='user', content='test'))
            path.write_text(json.dumps(item) + '\n', encoding='utf-8')
            state = self.change('fork', request_id='branch')
            self.assertNotEqual(first['sid'], state['sid'])
            self.assertEqual('test', state['turns'][0]['text'])
            self.assertFalse(state['capabilities']['resume'])

    def test_reject_mismatching_claude_project(self):
        write_json(self.root / 'settings.json', dict(model='claude-test'))
        target = providers.catalog('claude')[0]
        with patch.dict(os.environ, TEST_ROUTE=target['route']):
            with self.assertRaises((RuntimeError, ValueError)):
                self.open('claude', resume_id=str(uuid.uuid4()))

    def test_claude_permission_stream_reconciliation_and_usage(self):
        env = dict(ANTHROPIC_AUTH_TOKEN='PRIVATE_KEY', ANTHROPIC_MODEL='claude-test',
                   ANTHROPIC_BASE_URL='https://example.invalid')
        write_json(self.root / 'work.settings.json', dict(env=env))
        target = providers.catalog('claude')[-1]
        with patch.dict(os.environ, TEST_ROUTE=target['route']):
            state = self.open('claude', choice=target)
        self.assertEqual(['/compact', '/context'], state['capabilities'].get('commands'))
        self.assertFalse(state['capabilities']['resume'])
        self.change('send', request_id='z', text='hello')
        card = self.wait_for('permission')['card']
        self.change('answer', card_id=card['id'], option_id='allow')
        state = self.wait_for('completed')
        self.assertNotIn('PRIVATE_KEY', json.dumps(state))
        self.assertEqual(['hello', 'Hi!'], [t['text'] for t in state['turns'] if t['role'] != 'tool'])
        self.assertEqual('ok', state['turns'][-1]['output'])
        self.assertEqual(10, state['usage']['input_tokens'])
        self.assertTrue(state['capabilities']['resume'])
        self.assertFalse(state['capabilities']['rewind'])

    def test_dsh_resume_without_replayed_id_switch_and_permission(self):
        sid = str(uuid.uuid4())
        state = self.open('dsh', resume_id=sid)
        self.assertEqual(sid, state['sid'])
        self.assertFalse(state['capabilities']['images'])
        self.assertFalse(state['capabilities']['fork'])
        state = self.change('switch', request_id='next', choice=dict(id='glm', model='next', stamp='ok'))
        self.assertEqual('next', state['model'])
        saved = provider_switch.saved(self.server.store.root, self.pid, 'dsh', sid)
        self.assertEqual('next', (saved or {}).get('model'))
        self.current.update(generation=state['generation'])
        self.change('send', request_id='a', text='你好')
        state = self.wait_for('permission')
        self.assertEqual(['/test'], state['capabilities'].get('commands'))
        self.assertIn('dir', state['card']['text'])
        self.assertEqual('好的', next(t for t in state['turns'] if t['role'] == 'agent')['text'])
        self.change('answer', card_id=state['card']['id'], option_id='once')
        self.wait_for('completed')
        self.change('send', request_id='b', text='wait')
        self.wait_for('permission')
        self.change('interrupt')
        self.assertIsNone(self.wait_for('interrupted')['card'])
