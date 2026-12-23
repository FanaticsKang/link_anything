"""原生会话只在本机绑定。测试不启动实际模型，不使用真实的会话或项目。"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from link import cli, sessions
from link.ported import write_json
from link.store import Store


class TestSessions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.cwd = self.root / '模型 仓库'
        self.cwd.mkdir()
        self.store = Store(self.root / '数据 根')
        self.project = {'project_id': 'p', 'root': str(self.cwd), 'name': '模型'}
        write_json(self.store.root / 'cli_projects.json', {'p': self.project})
        self.env = {'CODEX_THREAD_ID': 'thread-abc'}

    def join(self, runtime='codex', env=None, terminal_id=None):
        ticket = sessions.issue_join(self.store, 'p', runtime, terminal_id)
        return sessions.join_session(self.store, ticket, env or self.env, self.cwd)

    def test_same_id_different_runtime(self):
        claude_env = {'CLAUDE_CODE_SESSION_ID': 'thread-abc'}
        claude = self.join('claude', claude_env)
        codex = self.join()
        self.assertNotEqual(claude['agent_id'], codex['agent_id'])
        self.assertRegex(codex['agent_id'], r'^[0-9a-f]{32}$')
        self.assertEqual(codex['role'], 'private')
        self.assertEqual(self.join(), codex)
        self.assertEqual(sessions.session_for(Store(self.store.root), self.env), codex)
        self.assertIsNone(sessions.session_for(self.store, self.env | claude_env))
        with mock.patch('socket.gethostname', return_value='another-machine'):
            self.assertIsNone(sessions.session_for(self.store, self.env))
            self.assertEqual(sessions.list_sessions(self.store), [])
        self.assertEqual(self.store.list_agents(), [])

    def test_join_once(self):
        with mock.patch('link.sessions.now', return_value=1000):
            stale = sessions.issue_join(self.store, 'p', 'codex')
        with mock.patch('link.sessions.now', return_value=1300), self.assertRaises(ValueError):
            sessions.join_session(self.store, stale, self.env, self.cwd)
        ticket = sessions.issue_join(self.store, 'p', 'codex')
        dsh = {'DSH_SESSION_ID': 's1'}
        for env, cwd in [(self.env, self.root), (dsh, self.cwd),
                         (self.env | dsh, self.cwd), ({}, self.cwd),
                         ({'CODEX_THREAD_ID': '../bad'}, self.cwd)]:
            with self.subTest(env=env, cwd=cwd), self.assertRaises(ValueError):
                sessions.join_session(self.store, ticket, env, cwd)
        self.assertEqual(sessions.list_sessions(self.store), [])
        rec = sessions.join_session(self.store, ticket, self.env, self.cwd)
        self.assertEqual(sessions.session_for(self.store, self.env | dsh), rec)
        with self.assertRaises(ValueError):
            sessions.join_session(self.store, ticket, self.env, self.cwd)

    def test_project_and_runtime(self):
        for project_id, runtime in [('p', 'shell'), ('missing', 'codex')]:
            with self.assertRaises(ValueError):
                sessions.issue_join(self.store, project_id, runtime)
        ticket = sessions.issue_join(self.store, 'p', 'codex')
        self.project['root'] = str(self.root)
        write_json(self.store.root / 'cli_projects.json', {'p': self.project})
        with self.assertRaises(ValueError):
            sessions.join_session(self.store, ticket, self.env, self.root)

    def test_ticket_race(self):
        ticket = sessions.issue_join(self.store, 'p', 'dsh')
        def consume(i):
            try:
                env = {'DSH_SESSION_ID': 'dsh-%d' % i}
                return sessions.join_session(self.store, ticket, env, self.cwd)
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=4) as pool:
            accepted = [r for r in pool.map(consume, range(4)) if r]
        self.assertEqual(len(accepted), 1)
        self.assertEqual(sessions.list_sessions(self.store), accepted)

    def test_terminal_binding(self):
        with self.assertRaises(ValueError):
            self.join(terminal_id='term-1')
        env = self.env | {'LINK_TERMINAL_ID': 'term-1'}
        rec = self.join(env=env, terminal_id='term-1')
        self.assertEqual(sessions.session_for(self.store, env), rec)
        self.assertIsNone(sessions.session_for(self.store, self.env))
        with self.assertRaises(ValueError):
            self.join(env=env | {'CODEX_THREAD_ID': 'another'}, terminal_id='term-1')
        with self.assertRaises(ValueError):
            self.join()

    def test_role_and_leave(self):
        rec = self.join()
        aid = rec['agent_id']
        self.assertEqual(sessions.native_id(self.store, aid), 'thread-abc')
        self.assertNotIn('thread-abc', json.dumps(sessions.list_sessions(self.store)))
        for change in [{'role': 'admin'}, {'native_id': 'other'}, {'project_id': 'q'},
                       {'users': 'everyone'}, {'capabilities': [None]}, {'revision': 2}]:
            with self.assertRaises(ValueError):
                sessions.update_session(self.store, aid, **change)
        meta = dict(name='Model', description='V2', capabilities=['model'],
                    users=['alice'], revision=uuid.uuid4().hex)
        sessions.update_session(self.store, aid, **meta)
        self.assertEqual(sessions.get_session(self.store, aid), rec | meta)
        for role in ('probing', 'serving', 'retiring'):
            sessions.set_role(self.store, aid, role)
            self.assertEqual(sessions.session_for(self.store, self.env)['role'], role)
            with self.assertRaises(ValueError):
                sessions.leave_session(self.store, aid)
        sessions.set_role(self.store, aid, 'private')
        sessions.leave_session(self.store, aid)
        self.assertIsNone(sessions.get_session(self.store, aid))
        self.assertIsNone(sessions.session_for(self.store, self.env))
        self.assertNotEqual(self.join()['agent_id'], aid)

    def test_no_zcode_install(self):
        home = self.root / '用户'
        home.mkdir()
        other = self.root / 'other'
        env = self.env | {'USERPROFILE': str(home), 'LINK_DATA': str(other)}
        ticket = sessions.issue_join(self.store, 'p', 'codex')
        prefix = ['--data-root', str(self.store.root)]
        out = io.StringIO()
        # 收件说明由另一模块负责，接入本身不应读旧应用日志或启动值守。
        native = SimpleNamespace(instructions=lambda store, session: 'Ready')
        with mock.patch.dict(os.environ, env, clear=True), contextlib.chdir(self.cwd), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                mock.patch('link.applog.scan', side_effect=AssertionError), \
                mock.patch.dict(sys.modules, {'link.native_cli': native}):
            self.assertEqual(cli.main(prefix + ['join', ticket]), 0)
            self.assertEqual(cli.main(prefix + ['join', ticket]), 1)
            rec = sessions.session_for(self.store, env)
            self.assertIn(rec['agent_id'], out.getvalue())
            self.assertEqual(cli.main(prefix + ['leave']), 0)
            self.assertIsNone(sessions.session_for(self.store, env))
        self.assertNotIn(ticket, out.getvalue())
        self.assertNotIn('thread-abc', out.getvalue())
        self.assertFalse(other.exists())
        self.assertFalse((home / '.zcode').exists())
        self.assertFalse(self.store.pending_wake())
        self.assertFalse(self.store.pending_requests())
        self.assertFalse(self.store.list_doorkeepers())


class TestCliIsolation(unittest.TestCase):
    def test_operator_blocked_before_join(self):
        with tempfile.TemporaryDirectory() as tmp:
            for key in ('CODEX_THREAD_ID', 'DSH_SESSION_ID', 'CLAUDE_CODE_SESSION_ID',
                        'LINK_TERMINAL_ID'):
                env = {'LINK_DATA': tmp, key: 'native-1'}
                with self.subTest(key=key), mock.patch.dict(os.environ, env, clear=True), \
                        contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as exc:
                        cli.main(['graph'])
                    self.assertEqual(exc.exception.code, 2)

    def test_utf8_pipeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp)
            store.register('A', 'legacy-1')
            env = {k: v for k, v in os.environ.items() if k in ('SYSTEMROOT', 'PATH')}
            env.update(USERPROFILE=tmp, LINK_DATA=tmp, ZCODE_SESSION_ID='legacy-1', PYTHONIOENCODING='cp1252')
            body = '多行问题\n确认方向？'
            result = subprocess.run([sys.executable, '-B', cli.SELF, 'send', '--body', '-'],
                                    env=env, input=body.encode('utf-8'), capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(store.pending('msgs')[0].read_text(encoding='utf-8'))['body'], body)
