"""只使用合成的本地索引和 App Server 回包。"""
from contextlib import nullcontext
from unittest.mock import patch

from link import consult_runtime as runtime
from tests.test_transcript import DesktopFiles, OTHER, SID, lines


class ConsultRuntimeTest(DesktopFiles):
    def setUp(self):
        super().setUp()
        self.codex()
        self.file.write_bytes(lines(self.header))
        self.db.execute('CREATE TABLE thread_spawn_edges(parent_thread_id, child_thread_id)')
        self.db.commit()
        self.row = dict(key='local', runtime='codex', sid=SID, root=self.cwd,
                        home=str(self.home), archived=False)
        self.thread = dict(id=SID, cwd=self.cwd, path=str(self.file), ephemeral=False,
                           source='appServer', originator='Codex Desktop', status=dict(type='idle'))
        self.turn = dict(id='last', status='completed', items=[])
        self.result = dict(sourceTurnId='last', responseId='response', text='answer')
        self.config = dict(web_search='disabled')
        self.requirements = dict(allowedWebSearchModes=['disabled'])
        self.hooks = dict(cwd=self.cwd, errors=[], hooks=[])
        self.calls = []
        self.enterContext(patch.object(runtime, '_proxy', return_value=nullcontext(self.rpc)))

    def rpc(self, method, **params):
        self.calls.append((method, params))
        if method == 'config/read':
            self.assertEqual(params['cwd'], self.cwd)
            return dict(config=self.config)
        if method == 'configRequirements/read':
            return dict(requirements=self.requirements)
        if method == 'hooks/list':
            target = dict(cwds=[self.cwd]) if self.thread['status']['type'] == 'notLoaded' else dict(threadId=SID)
            self.assertEqual(params, target)
            return dict(data=[self.hooks])
        self.assertEqual(params['threadId'], SID)
        if method == 'thread/read':
            self.assertFalse(params.get('includeTurns'))
            return dict(thread=self.thread)
        if method == 'thread/resume':
            self.assertEqual(params, dict(threadId=SID, excludeTurns=True))
            self.thread['status'] = dict(type='idle')
            return dict(thread=self.thread)
        if method == 'thread/turns/list':
            self.assertEqual(params, dict(threadId=SID, limit=1, sortDirection='desc', itemsView='notLoaded'))
            return dict(data=[self.turn])
        if method == 'thread/sample':
            self.assertEqual(params['expectedTurnId'], 'last')
            self.assertIs(params['allowInProgressTurn'], False)
            self.assertIs(params['disableMcp'], True)
            self.assertIn('external question', params['prompt'])
            return self.result
        if method == 'thread/archive':
            return {}
        self.fail(method)

    def ask(self, resume=False, valid=lambda: True):
        return runtime.answer(self.row, 'external question', resume, valid)

    def methods(self):
        return [name for name, _ in self.calls]

    def test_changed_turn(self):
        self.result['sourceTurnId'] = 'later'
        with self.assertRaisesRegex(ValueError, '^unavailable$'):
            self.ask()
        self.assertEqual(self.methods().count('thread/sample'), 1)

    def test_closed_requires_confirmation(self):
        self.thread['status'] = dict(type='notLoaded')
        self.assertEqual(runtime.state(self.row), 'closed')
        with self.assertRaisesRegex(ValueError, '^closed$'):
            self.ask()
        self.assertEqual(self.methods(), ['thread/read', 'thread/read'])
        self.assertEqual(self.ask(resume=True), 'answer')
        self.assertEqual(self.methods().count('thread/resume'), 1)
        self.assertEqual(self.methods().count('thread/sample'), 1)

    def test_expiry_before_restore_and_after_restore(self):
        self.thread['status'] = dict(type='notLoaded')
        with self.assertRaises(ValueError):
            self.ask(True, lambda: False)
        self.assertNotIn('thread/resume', self.methods())
        with self.assertRaises(ValueError):
            self.ask(True, lambda: 'thread/resume' not in self.methods())
        self.assertIn('thread/resume', self.methods())
        self.assertNotIn('thread/sample', self.methods())

    def test_busy_stays_untouched(self):
        self.thread['status'] = dict(type='active', activeFlags=['waitingOnApproval'])
        self.assertEqual(runtime.state(self.row), 'busy')
        with self.assertRaisesRegex(ValueError, '^busy$'):
            self.ask(True)
        self.assertFalse(runtime.archive(self.row))
        self.assertEqual(set(self.methods()), {'thread/read'})
        self.thread['status'] = dict(type='idle')
        self.turn['status'] = 'inProgress'
        with self.assertRaisesRegex(ValueError, '^busy$'):
            self.ask()
        self.assertNotIn('thread/sample', self.methods())

    def test_running_or_unread_local_task_blocks_stale_status(self):
        from link import desktop_observer
        snapshot = desktop_observer.read_session(self.row, {})
        self.row.update(cursor=snapshot['cursor'], task='running')
        self.thread['status'] = dict(type='notLoaded')
        self.assertEqual(runtime.state(self.row), 'busy')
        with self.assertRaisesRegex(ValueError, '^busy$'):
            self.ask(True)
        self.assertFalse(runtime.archive(self.row))
        self.row['task'] = 'completed'
        self.assertEqual(runtime.state(self.row), 'closed')
        self.thread['status'] = dict(type='idle')
        with self.file.open('ab') as stream:
            stream.write(lines(dict(type='event_msg', payload=dict(type='task_started'))))
        self.assertEqual(runtime.state(self.row), 'busy')
        self.assertFalse(runtime.archive(self.row))
        self.assertEqual(set(self.methods()), {'thread/read'})

    def test_tool_or_missing_result_is_not_an_answer(self):
        for changed in [dict(text=None), dict(text=' '), dict(responseId='')]:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.result = dict(dict(sourceTurnId='last', responseId='r', text='secret'), **changed)
                self.ask()

    def test_local_permissions_are_checked_again_at_sample(self):
        self.assertTrue(runtime.can_serve(self.row))
        for mode in ['cached', 'live']:
            self.config['web_search'] = mode
            self.assertFalse(runtime.can_serve(self.row))
            with self.assertRaises(ValueError):
                self.ask()
        self.config['web_search'] = 'disabled'
        self.hooks['hooks'] = [dict(enabled=True, eventName='userPromptSubmit')]
        self.assertFalse(runtime.can_serve(self.row))
        self.thread['status'] = dict(type='notLoaded')
        with self.assertRaises(ValueError):
            self.ask(True)
        self.assertNotIn('thread/sample', self.methods())
        self.assertNotIn('thread/resume', self.methods())

    def test_project_defaults_cannot_block_thread_overrides(self):
        for policy in [None, {}, dict(allowedWebSearchModes=None),
                       dict(allowedWebSearchModes=['cached']), dict(allowedWebSearchModes=['disabled', 'live'])]:
            self.requirements = policy
            self.assertFalse(runtime.can_serve(self.row))
            with self.assertRaises(ValueError):
                self.ask()
        self.assertNotIn('thread/sample', self.methods())
        self.requirements = dict(allowedWebSearchModes=[])
        self.config['web_search'] = None
        self.assertTrue(runtime.can_serve(self.row))

    def test_archive_does_not_stop_active_descendants(self):
        self.db.execute('INSERT INTO thread_spawn_edges VALUES (?, ?)', (SID, OTHER))
        self.db.commit()

        def child(method, **params):
            if method == 'thread/read' and params['threadId'] == OTHER:
                return dict(thread=dict(id=OTHER, status=dict(type='active')))
            return self.rpc(method, **params)

        with patch.object(runtime, '_proxy', return_value=nullcontext(child)):
            self.assertFalse(runtime.archive(self.row))
        self.assertNotIn('thread/archive', self.methods())

    def test_original_root_changes_while_checking_permissions(self):
        def changed(method, **params):
            if method == 'hooks/list':
                self.thread['cwd'] = str(self.home)
            return self.rpc(method, **params)

        with patch.object(runtime, '_proxy', return_value=nullcontext(changed)):
            for status in ('idle', 'notLoaded'):
                self.thread.update(cwd=self.cwd, status=dict(type=status))
                with self.subTest(status=status), self.assertRaisesRegex(ValueError, '^unavailable$'):
                    self.ask(True)
        self.assertNotIn('thread/resume', self.methods())
        self.assertNotIn('thread/sample', self.methods())

    def test_missing_source_cannot_serve(self):
        self.turn['id'] = ''
        self.assertFalse(runtime.can_serve(self.row))
        with self.assertRaises(ValueError):
            self.ask()
        self.assertNotIn('thread/sample', self.methods())

    def test_no_server_or_invalid_reply(self):
        for reason, status in [('offline', 'offline'), ('native error', 'unavailable')]:
            with patch.object(runtime, '_proxy', side_effect=ValueError(reason)):
                self.assertEqual(runtime.state(self.row), status)
                self.assertFalse(runtime.can_serve(self.row))
                with self.assertRaisesRegex(ValueError, f'^{status}$'):
                    self.ask(True)
                self.assertFalse(runtime.archive(self.row))

    def test_wrong_identity_or_unknown_state(self):
        original = self.thread
        for changed in [dict(id=OTHER), dict(cwd=str(self.home)), dict(ephemeral=True),
                        dict(path=str(self.root)), dict(source={'subAgent': 'review'}),
                        dict(environments=[dict(environmentId='remote', cwd=self.cwd)]),
                        dict(environments=[dict(environmentId='local', cwd=str(self.home))]),
                        dict(parentThreadId=OTHER), dict(attachedToThreadId=OTHER),
                        dict(status=dict(type='systemError'))]:
            with self.subTest(changed=changed):
                self.thread = dict(original, **changed)
                self.assertEqual(runtime.state(self.row), 'unavailable')
                with self.assertRaises(ValueError):
                    self.ask(True)
        self.assertEqual(set(self.methods()), {'thread/read'})

    def test_local_header_or_archive_changed(self):
        self.file.write_bytes(lines(dict(type='session_meta', payload=dict(id=OTHER, cwd=self.cwd))))
        self.assertEqual(runtime.state(self.row), 'unavailable')
        self.file.write_bytes(lines(self.header))
        self.db.execute('UPDATE threads SET archived=1')
        self.db.commit()
        with self.assertRaises(ValueError):
            self.ask(True)
        self.assertNotIn('thread/sample', self.methods())

    def test_dsh_is_never_activated(self):
        self.row.update(runtime='dsh')
        self.assertFalse(runtime.supported('dsh'))
        self.assertEqual(runtime.state(self.row), 'unavailable')
        self.assertFalse(runtime.archive(self.row))
        with self.assertRaises(ValueError):
            self.ask(True)
        self.assertFalse(self.calls)

    def test_archive_verifies_native_result(self):
        self.assertFalse(runtime.archive(self.row))
        self.assertIn('thread/archive', self.methods())

        def archive(method, **params):
            if method == 'thread/archive':
                self.db.execute('UPDATE threads SET archived=1')
                self.db.commit()
                directory = self.home / 'archived_sessions'
                directory.mkdir()
                self.file.rename(directory / self.file.name)
            return self.rpc(method, **params)
        with patch.object(runtime, '_proxy', return_value=nullcontext(archive)):
            self.assertTrue(runtime.archive(self.row))
