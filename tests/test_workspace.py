"""工作台只使用本机授权，长轮询和输入不经过旧消息管道。"""
import http.client
import importlib.util
import json
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from link import sessions, ui
from link.adapters import codex
from tests.uichrome import UiChromeCase, cdp

HAS_TERMINAL = sys.platform == 'win32' and importlib.util.find_spec('winpty') is not None


class WorkspaceCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / '项目 a'
        self.project.mkdir()
        self.server = ui.make_server(self.root / 'data', token='local')
        self.store = self.server.store
        threading.Thread(target=self.server.serve_forever, args=(0.03,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, path, body=None, expected=200, **headers):
        con = http.client.HTTPConnection(*self.server.server_address, timeout=7)
        headers = {'Authorization': 'Bearer local', 'Content-Type': 'application/json', **headers}
        try:
            if body is None:
                con.request('GET', path, headers=headers)
            else:
                con.request('POST', path, json.dumps(body), headers=headers)
            response = con.getresponse()
            data = response.read()
            self.assertEqual(expected, response.status, (path, data[:300]))
            if 'application/json' in response.getheader('Content-Type', ''):
                return json.loads(data)
            return data
        finally:
            con.close()

    def project_id(self):
        return self.call('/api/project/add', {'root': str(self.project)})['project_id']

    def test_terminal_local_only(self):
        path = '/api/terminal/read'
        data = dict(terminal_id='missing', client_id='a', after=0)
        self.call(path, data, 403, Host='tester.invalid')
        self.call(path, data, 403, Authorization='')
        self.call(path, data, 403, Origin='https://example.com')
        self.call(path, data, 404)
        self.call('/api/workspace', None, 403, Authorization='bad')
        self.call('/api/project/add', {'root': '.'}, 400)
        self.call('/api/terminal/open', dict(project_id=self.project_id(), client_id='a',
                  runtime='cmd', cols=80, rows=24), 400)

    def test_codex_account_quota_is_local_and_filtered(self):
        route = '/api/terminal/codex-quota'
        data = {'terminal_id': 'demo'}
        script = r"""
import json, sys
assert sys.argv[1:] == ['app-server', '--listen', 'stdio://']
init = json.loads(input())
assert init['method'] == 'initialize'
print(json.dumps({'id': init['id'], 'result': {}}), flush=True)
assert json.loads(input())['method'] == 'initialized'
request = json.loads(input())
assert request['method'] == 'account/rateLimits/read'
print(json.dumps({'method': 'configWarning', 'params': {}}))
bucket = dict(primary=dict(usedPercent=49, windowDurationMins=10080), secondary=None,
              credits=dict(hasCredits=False, balance='0'))
result = dict(accountId='private', rateLimitsByLimitId=dict(codex=bucket), rateLimits={})
print(json.dumps({'id': request['id'], 'result': result}), flush=True)
sys.stdin.read()
"""
        with patch.object(codex, 'launch_argv', return_value=[sys.executable, '-u', '-c', script]) as launch:
            self.call(route, data, 403, Authorization='')
            self.call(route, data, 403, Origin='https://example.com')
            self.call(route, data, 404)
            info = dict(runtime='dsh', exited=False, read_only=False)
            with patch.object(self.server.terminals, 'info', return_value=info):
                self.call(route, data, 400)
                info.update(runtime='codex', read_only=True)
                self.call(route, data, 403)
                launch.assert_not_called()
                info.update(read_only=False)
                self.assertEqual(self.call(route, data), {'quota': '本周 剩余 51%'})

    def test_codex_quota_respects_provider_and_generation(self):
        route = '/api/terminal/codex-quota'
        data = dict(terminal_id='demo', generation=1)
        info = dict(runtime='codex', exited=False, read_only=False, generation=1, switching=False)
        with patch.object(self.server.terminals, 'info', return_value=info), \
                patch.object(codex, 'read_quota', return_value='default') as account:
            for key in ('provider:work', 'profile:work', 'default'):
                info['selection'] = dict(id=key, provider='work')
                self.assertEqual(self.call(route, data), {'quota': ''})
            info['selection'] = dict(id='default', provider='openai')
            self.call(route, dict(data, generation=0), 409)
            info['switching'] = True
            self.call(route, data, 409)
            account.assert_not_called()
            info['switching'] = False
            self.assertEqual(self.call(route, data), {'quota': 'default'})

    def test_codex_quota_windows_and_credits(self):
        bucket = dict(primary=dict(windowDurationMins=300, usedPercent=100),
                      secondary=dict(windowDurationMins=10080, usedPercent=0),
                      credits=dict(hasCredits=True, balance='12.50'))
        self.assertEqual(codex.format_quota(dict(rateLimits=bucket)), '5 小时 剩余 0% · 本周 剩余 100% · 剩余点数 12.50')
        self.assertEqual(codex.format_quota(dict(rateLimits=dict(primary=dict(usedPercent=-10)))), '')
        self.assertEqual(codex.format_quota({'rateLimitsByLimitId': {'other': bucket}}), '')
        with patch.object(codex, 'launch_argv', side_effect=RuntimeError('missing')):
            self.assertEqual(codex.read_quota(), '')

    def test_project_paths(self):
        pid = self.project_id()
        self.assertEqual(pid, self.project_id())
        other = self.root / 'b' / self.project.name
        other.mkdir(parents=True)
        self.assertNotEqual(pid, self.call('/api/project/add', {'root': str(other)})['project_id'])
        self.project.rmdir()
        self.call('/api/terminal/open', dict(project_id=pid, runtime='claude', client_id='x',
                  cols=80, rows=24), 400)
        state = self.call('/api/workspace')
        self.assertEqual(len(state['cli_projects']), 2)
        self.assertFalse(state['cli_projects'][0]['available'])

    def test_project_file_preview_confines_paths_and_does_not_open_urls(self):
        route = '/api/project/files'
        data = dict(project_id=self.project_id(), runtime='codex')
        (self.project / '示例.py').write_text('example', encoding='utf8')
        self.assertEqual(self.call(route, dict(data, query='示例'))['paths'], ['示例.py'])
        self.assertEqual(self.call(route, dict(data, path='示例.py'))['text'], 'example')
        for path in ('../outside.py', 'https://invalid.example/a', '.git/config', 'file:stream'):
            self.call(route, dict(data, path=path), 400)
        self.call(route, data, 403, Authorization='')

    def test_dsh_skill_names_are_local_and_separate_from_tui_commands(self):
        data = dict(project_id=self.project_id(), runtime='dsh', skills=True)
        with tempfile.TemporaryDirectory() as home, patch.dict('os.environ', {'DSH_HOME':home,'USERPROFILE':home}):
            folder = Path(home)/'skills'/'example'
            folder.mkdir(parents=True)
            (folder/'SKILL.md').write_text('---\nname: build-test\n---\nprivate',encoding='utf8')
            result = self.call('/api/project/files',data)
            self.assertIn('/build-test', result['skills'])
            self.assertNotIn('private',str(result))
            self.call('/api/project/files',dict(data,runtime='codex'),400)

    @unittest.skipUnless(HAS_TERMINAL, '需要 Windows ConPTY')
    def test_transcript_and_takeover_require_same_verified_idle_terminal(self):
        import sqlite3
        from link import providers
        from contextlib import closing
        sid = str(uuid.uuid4())
        pid = self.project_id()
        client = 'writer'
        project = str(self.project)
        self.enterContext(patch.dict('os.environ', {'CODEX_HOME': str(self.root)}))
        row = self.root / 'sessions' / f'rollout-2026-12-25T00-00-00-{sid}.jsonl'
        row.parent.mkdir()
        with closing(sqlite3.connect(self.root / 'state_5.sqlite')) as con:
            con.execute('CREATE TABLE threads (id, cwd, rollout_path, model_provider, archived)')
            con.execute('INSERT INTO threads VALUES (?, ?, ?, ?, 0)', (sid, project, str(row), 'openai'))
            con.commit()
        rows = [dict(type='session_meta', payload=dict(id=sid, cwd=project)),
                dict(type='event_msg', payload=dict(type='user_message', message='你好'))]
        row.write_text(''.join(json.dumps(r)+'\n' for r in rows),encoding='utf8')
        args = dict(runtime='codex', project_id=pid, client_id=client, cols=80, rows=24)
        cli = [sys.executable, '-u', '-c', "import msvcrt;print('READY');msvcrt.getwch()"]
        with patch('link.terminal.launch_argv',return_value=cli):
            opened = self.call('/api/terminal/open', args)
        tid = opened['terminal_id']
        item = self.server.terminals._get(tid)
        data = dict(terminal_id=tid, client_id=client, generation=0)
        route = '/api/terminal/transcript'
        self.assertEqual('waiting', self.call(route, data)['status'])
        item.provider.selection = providers.catalog('codex')[0]
        item.provider.codex_line = (sid,'gpt-test')
        item.provider.codex_busy = False
        view = self.call(route,data)
        self.assertEqual(view['turns'][0]['text'],'你好')
        self.assertNotIn('turns', self.call(route,dict(data,version=view['version'])))
        with patch.object(item.provider,'report',return_value=dict(session_id=str(uuid.uuid4()))):
            changed = self.call(route,data)
            self.assertNotIn('turns',changed)
            self.assertTrue(changed['detached'])
        self.call(route,dict(data,generation=1),409)
        self.call(route,dict(data,limit=-1),400)
        takeover = dict(data, writer=client, request_id='takeover', action='takeover',sid=sid, confirmed=True,seq=0)
        native = '/api/terminal/structured'
        self.call(native, dict(takeover,confirmed=False),409)
        self.call(native, dict(takeover,sid=str(uuid.uuid4())),409)
        item.provider.codex_busy = True
        self.call(native,takeover,409)
        self.assertFalse(item.exited)
        item.provider.codex_busy = False
        fixture = str(Path(__file__).with_name('structured_fixture.py').resolve())
        with patch('link.terminal.launch_argv',return_value=[sys.executable,'-I',fixture,'codex']):
            state = self.call(native,takeover)
            self.assertEqual(sid,state['sid'])
            self.assertEqual([],self.server.terminals.list_terminals())
            self.call('/api/terminal/resume', dict(args,resume_id=sid),409)
            close = {key: state[key] for key in ('chat_id','sid','generation')}
            self.call(native,dict(close,action='close',client_id=client,handoff=True))
        with patch('link.terminal.launch_argv',return_value=cli):
            resumed = self.call('/api/terminal/resume',dict(args,resume_id=sid))
        self.assertEqual(sid, self.server.terminals._get(resumed['terminal_id']).resume_id)

    def test_pick_project_folder_is_local_and_does_not_add_project(self):
        route = '/api/project/pick'
        with patch.object(ui.workspace, 'pick_project_folder',
                          return_value=str(self.project)) as pick:
            self.call(route, {}, 403, Authorization='')
            self.call(route, {}, 403, Origin='https://example.com')
            pick.assert_not_called()
            self.assertEqual(self.call(route, {'root': str(self.project)}),
                             {'root': str(self.project)})
            pick.assert_called_once_with(str(self.project))
        self.assertEqual(self.call('/api/workspace')['cli_projects'], [])
        with patch.object(ui.workspace, 'pick_project_folder', return_value=''):
            self.assertEqual(self.call(route, {}), {'root': ''})

    def open_child(self, runtime='codex'):
        argv = [sys.executable, '-u', '-c', "print('READY');input()"]
        with patch('link.terminal.launch_argv', return_value=argv):
            return self.call('/api/terminal/open', dict(project_id=self.project_id(), runtime=runtime,
                             cols=96, rows=26, client_id='writer'))

    def test_resume_requires_local_access_and_uuid(self):
        route = '/api/terminal/resume'
        args = dict(project_id=self.project_id(), runtime='codex', client_id='writer', cols=90, rows=24)
        self.call(route, args, 403, Authorization='')
        self.call(route, args, 403, Origin='https://example.com')
        with patch('link.terminal.launch_argv', return_value=[sys.executable, '-c', 'input()']):
            self.call(route, args, 400)
            for value in ('', '  ', 'invalid', '--last', 123):
                self.call(route, dict(args, resume_id=value), 400)
        self.assertEqual(self.server.terminals.list_terminals(), [])

    @unittest.skipUnless(HAS_TERMINAL, '需要 Windows ConPTY')
    def test_resume_uuid_without_previous_terminal(self):
        route = '/api/terminal/resume'
        project = self.project_id()
        script = "import sys; print('ARGS|' + '|'.join(sys.argv[1:])); input()"
        for runtime, flag in [('claude', '--resume'), ('codex', 'resume'), ('dsh', '--resume')]:
            with self.subTest(runtime=runtime):
                session_id = str(uuid.uuid4())
                args = dict(project_id=project, runtime=runtime, client_id='writer',
                            cols=90, rows=24, resume_id=session_id)
                with patch('link.terminal.launch_argv', return_value=[sys.executable, '-u', '-c', script]):
                    item = self.call(route, args)
                    self.call(route, args, 400)
                self.assertEqual((item['project_id'], item['runtime']), (project, runtime))
                self.assertNotIn(session_id, str(self.call('/api/workspace')))
                deadline = time.monotonic() + 8
                after, output = 0, ''
                while session_id not in output:
                    self.assertLess(time.monotonic(), deadline)
                    block = self.call('/api/terminal/read', dict(terminal_id=item['terminal_id'], after=after,
                                                                client_id='writer'))
                    after = block['next']
                    output += block['data']
                self.assertIn('ARGS|' + flag + '|' + session_id, output)
        self.assertEqual(sessions.list_sessions(self.store), [])

    def test_resume_rejects_already_bound_external_session(self):
        project = self.project_id()
        session_id = str(uuid.uuid4())
        ticket = sessions.issue_join(self.store, project, 'codex')
        sessions.join_session(self.store, ticket, {'CODEX_THREAD_ID': session_id}, self.project)
        with patch('link.terminal.launch_argv', return_value=[sys.executable, '-c', 'input()']):
            self.call('/api/terminal/resume', dict(project_id=project, runtime='codex', client_id='writer',
                       cols=90, rows=24, resume_id=session_id.upper()), 400)
        self.assertEqual(self.server.terminals.list_terminals(), [])

    @unittest.skipUnless(HAS_TERMINAL, '需要 Windows ConPTY')
    def test_restart_exited_dsh_resumes_original_session(self):
        session_id = str(uuid.uuid4())
        args = dict(project_id=self.project_id(), runtime='dsh', client_id='writer', cols=90, rows=24)
        script = f"print('Resume with the command below:\\ndsh-tui --resume {session_id}'); input()"
        with patch('link.terminal.launch_argv', return_value=[sys.executable, '-u', '-c', script]):
            previous = self.call('/api/terminal/open', args)
        tid = previous['terminal_id']
        restart = dict(terminal_id=tid, cols=90, rows=24, client_id='writer')
        self.call('/api/terminal/restart', restart, 400)
        self.call('/api/terminal/close', {'terminal_id': tid})
        script = f"print('Resume with the command below:\\ndsh-tui --resume {session_id}')"
        with patch('link.terminal.launch_argv', return_value=[sys.executable, '-u', '-c', script]):
            previous = self.call('/api/terminal/open', args)
        restart['terminal_id'] = previous['terminal_id']
        deadline = time.monotonic() + 8
        while not self.server.terminals.info(previous['terminal_id'])['exited']:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.03)
        script = "import sys; print('|'.join(sys.argv[1:])); input()"
        with patch('link.terminal.launch_argv', return_value=[sys.executable, '-u', '-c', script]):
            resumed = self.call('/api/terminal/restart', restart)
        self.assertNotEqual(resumed['terminal_id'], previous['terminal_id'])
        self.assertEqual(resumed['project_id'], previous['project_id'])
        self.assertEqual([term['terminal_id'] for term in self.server.terminals.list_terminals()],
                         [resumed['terminal_id']])
        deadline = time.monotonic() + 8
        after, output = 0, ''
        while '--resume|' + session_id not in output:
            self.assertLess(time.monotonic(), deadline)
            block = self.call('/api/terminal/read', dict(terminal_id=resumed['terminal_id'], after=after,
                                                        client_id='writer'))
            after = block['next']
            output += block['data']

    @unittest.skipUnless(HAS_TERMINAL, '需要 Windows ConPTY')
    def test_terminal_tab_reconnect(self):
        self.assertIn(b'xterm.js', self.call('/workspace'))
        a, b = self.open_child(), self.open_child()
        self.assertNotEqual(a['pid'], b['pid'])
        data = dict(terminal_id=a['terminal_id'], client_id='writer')
        self.call('/api/terminal/input', dict(data, data='example', seq=1))
        self.call('/api/terminal/input', dict(data, data='example', seq=1))
        self.call('/api/terminal/input', dict(data, client_id='other', data='oops', seq=2), 403)
        self.assertEqual(a['pid'], self.call('/api/workspace')['terminals'][0]['pid'])
        other = self.call('/api/terminal/read', dict(data, terminal_id=b['terminal_id'], after=0))
        self.assertNotIn('example', other['data'])
        self.call('/api/terminal/close', {'terminal_id': a['terminal_id']})
        self.assertEqual(len(self.call('/api/workspace')['terminals']), 1)

    def test_external_leave_keeps_process(self):
        project = self.project_id()
        command = self.call('/api/session/join-ticket', dict(project_id=project, runtime='codex'))['prompt']
        ticket = command.split(' join ')[1].split()[0]
        session = sessions.join_session(self.store, ticket, {'CODEX_THREAD_ID': 'original'}, self.project)
        self.assertNotIn(ticket, str(self.call('/api/state')))
        with patch.object(self.server.terminals, 'close') as close:
            self.call('/api/session/leave', dict(agent_id=session['agent_id']))
            close.assert_not_called()
        self.assertEqual([], sessions.list_sessions(self.store))

    @unittest.skipUnless(HAS_TERMINAL, '需要 Windows ConPTY')
    def test_publish_freezes_owner_input(self):
        item = self.open_child()
        tid = item['terminal_id']
        ticket = sessions.issue_join(self.store, self.project_id(), 'codex', tid)
        agent = sessions.join_session(self.store, ticket, {'CODEX_THREAD_ID': str(uuid.uuid4()),
                                      'LINK_TERMINAL_ID': tid}, self.project)
        aid = agent['agent_id']
        self.store.write_heartbeat()
        with patch('link.adapters.codex.available', return_value=True):
            self.call('/api/session/publish', dict(agent_id=aid, name='标定', capabilities=['extrinsics']))
        self.assertTrue(self.call('/api/workspace')['terminals'][0]['read_only'])
        data = dict(terminal_id=tid, client_id='writer', seq=1, data='task')
        self.call('/api/terminal/input', data, 403)
        self.call('/api/terminal/input', dict(data, client_id='second'), 403)
        self.assertEqual(self.server.terminals.info(tid)['seq'], 0)
        self.call('/api/session/unpublish', dict(agent_id=aid))
        self.call('/api/terminal/input', data)

    def test_assets(self):
        self.call('/static/../ui.py', None, 404)
        for name in ui.workspace.ASSETS:
            content = self.call('/static/' + name)
            self.assertTrue(content)
            if name in ('sessions.js', 'terminal.js', 'chat.js', 'models.js'):
                self.assertLess(len(content.splitlines()), 800)
                for unsafe in (b'innerHTML', b'insertAdjacentHTML', b'fetch(', b'eval('):
                    self.assertNotIn(unsafe, content)

    def test_local_card_busy_during_rearm(self):
        from link.ported import write_json
        ticket = sessions.issue_join(self.store, self.project_id(), 'dsh')
        agent = sessions.join_session(self.store, ticket, {'DSH_SESSION_ID': 'waiting'}, self.project)
        aid = agent['agent_id']
        sessions.update_session(self.store, aid, role='serving', revision='a' * 32,
                                capabilities=['extrinsics'])
        write_json(self.store.root / 'native' / 'listeners' / (aid + '.json'),
                   dict(revision='a' * 32, rearming=True, until=0))
        self.assertEqual(self.call('/api/workspace')['sessions'][0]['availability'], 'busy')

    @unittest.skipUnless(HAS_TERMINAL, '需要 Windows ConPTY')
    def test_exit_without_browser_releases_session(self):
        import time
        item = self.open_child()
        tid = item['terminal_id']
        ticket = sessions.issue_join(self.store, self.project_id(), 'codex', tid)
        sessions.join_session(self.store, ticket, {'CODEX_THREAD_ID': 'original',
                              'LINK_TERMINAL_ID': tid}, self.project)
        self.call('/api/terminal/input', dict(terminal_id=tid, client_id='writer', seq=1, data='x\r'))
        deadline = time.monotonic() + 8
        while sessions.list_sessions(self.store) and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertEqual(sessions.list_sessions(self.store), [])

    def test_input_does_not_block_another_terminal(self):
        entered, done = threading.Event(), threading.Event()

        def hold(*args):
            entered.set()
            done.wait(6)
            return 1

        with patch.object(self.server.terminals, 'write', side_effect=hold):
            worker = threading.Thread(target=self.call, args=('/api/terminal/input',
                                      dict(terminal_id='a', client_id='alice', seq=1, data='x')))
            worker.start()
            try:
                self.assertTrue(entered.wait(3))
                self.assertTrue(self.server.workspace_lock.acquire(timeout=1))
                self.server.workspace_lock.release()
            finally:
                done.set()
                worker.join(4)

    @unittest.skipUnless(HAS_TERMINAL, '需要 Windows ConPTY')
    def test_recover_only_dead_embedded_sessions(self):
        tid = self.open_child()['terminal_id']
        for native, terminal_id in (('live', tid), ('external', None), ('missing', 'abc123')):
            env = {'CODEX_THREAD_ID': native}
            if terminal_id:
                env['LINK_TERMINAL_ID'] = terminal_id
            ticket = sessions.issue_join(self.store, self.project_id(), 'codex', terminal_id)
            agent = sessions.join_session(self.store, ticket, env, self.project)
            if native == 'missing':
                sessions.update_session(self.store, agent['agent_id'], role='serving', revision='a' * 32,
                                        capabilities=['extrinsics'], users=['alice'])
        ui.workspace.recover_orphans(self.store)
        self.assertEqual({s['terminal_id'] for s in sessions.list_sessions(self.store)}, {None, tid})


@unittest.skipUnless(HAS_TERMINAL, '需要 Windows ConPTY')
class TestWorkspacePage(UiChromeCase):
    def setUp(self):
        # 页面用例默认模拟账户额度不可读，绝不读取测试机上的真实账号。
        self.account_quota = self.enterContext(patch.object(codex, 'read_quota', return_value=''))

    def test_typing_and_queue_before_terminal_is_ready(self):
        self.open_project()
        self.js("""window.original_open = api; window.inputs = [];
            api = async (path, body) => {
              if (path === 'terminal/open') await new Promise(done => window.finish_open = done);
              if (path === 'terminal/input') inputs.push(body.data);
              return original_open(path,body);
            }""")
        script = r"""
print('\x1b[?2004hREADY\n  ╭──────────────────╮\n  ⌸ ❯                ⛶\n  ╰──────────────────╯\x1b[3;7H',end='',flush=True)
line = input()
print('\x1b[2J\x1b[HRECEIVED',repr(line),flush=True)
input()
"""
        with patch('link.terminal.launch_argv', return_value=[sys.executable, '-u', '-c', script]):
            self.click('[data-runtime=dsh]')
            self.wait("!!window.finish_open")
            self.assertTrue(self.js("$('compose').checkVisibility() && !$('compose').disabled"))
            self.js("$('compose').value='early'; $('compose').dispatchEvent(new Event('input'))")
            self.click('#send')
            self.assertIn('early', self.js("$('pending-list').innerText"))
            self.js("finish_open()")
            # ConPTY 可能先询问终端属性和焦点，打印的前缀和消息也可能分两帧到达。
            self.wait("""active_screen?.term && active_screen.queue.seq===inputs.length &&
                document.querySelector('.xterm-rows').textContent.includes("RECEIVED 'early'")""")
            data = self.js('inputs')
            self.assertIn(data[:-2], [[], ['\x1b[?1;2c', '\x1b[O']])
            self.assertEqual(data[-2:], ['\x1b[200~early\x1b[201~', '\r'])

    def test_background_models_and_quota_without_prompt(self):
        self.start_chat("print('READY');input()")
        self.js("""state.catalog = {codex:[{id:'default',provider:'openai',model:'base',
            models:['base','other'],quota:'5 小时 剩余 73%',at:Date.now()}]};
            render_chat(active_screen)""")
        self.assertFalse(self.js("$('model').disabled"))
        self.click('#model')
        self.assertIn('other', self.js("$('model-options').innerText"))
        self.assertIn('73%', self.js("$('quota').innerText"))
        self.click('#close-model')
        self.assertTrue(self.js("$('model-panel').hidden"))
        self.assertEqual(self.js("active_screen.queue.seq"), 0)

    def test_cached_codex_model_matches_live_row_before_selecting(self):
        self.start_chat(r"""
import msvcrt
def show(text, cursor):
    print('\x1b[?2004h\x1b[2J\x1b[HREADY\n'+text+'\x1b['+cursor+'H',end='',flush=True)
def expect(keys):
    for ch in keys:
        assert msvcrt.getwch()==ch
show('› Ask Codex to do anything\n\n  Model A · project','2;3')
expect('/model')
show('› /model\n\n  Model A · project','2;9')
expect('\r')
show('Select Model\n› 1. Model A (current)\n  2. Model B\nenter select · s session · esc back','3;1')
expect('\xe0P')
show('Select Model\n  1. Model A (current)\n› 2. Model B\nenter select · s session · esc back','4;1')
expect('s')
show('› Ask Codex to do anything\n\n  Model B · project','2;3')
input()
""")
        self.wait("active_screen.control_prompt===''")
        self.js("""state.catalog={codex:[{id:'default',model:'model-a',models:['model-b','model-a']}]};
            render_chat(active_screen)""")
        self.click('#model')
        self.click('#model-options button')
        self.wait("$('model-name').textContent==='Model B' && !active_screen.controlling")
        self.assertEqual(self.texts('.chat-user'), [])

    def test_preselect_codex_model_before_launch_and_dispatch_after_confirmation(self):
        from link.model_catalog import Catalog
        self.open_project()
        self.server.model_catalog = Catalog()
        self.server.model_catalog._rows = {'codex':[dict(id='default',model='model-a',stamp='x',
                                                         models=['model-a','model-b','model-c'])]}
        self.js("""window.original_api = api; window.inputs=[];
            api=async(path,body)=>{
                if(path==='terminal/open') await new Promise(done=>window.complete_open=done);
                if(path==='terminal/input') inputs.push(body.data);
                if(path==='terminal/input' && body.data.endsWith('[B'))
                    await new Promise(done=>window.resume_move=done);
                return original_api(path,body);
            }; run_action(refresh)""")
        self.wait("!!state.catalog")
        script = r"""
import msvcrt, pathlib, time
def show(text, cursor):
    print('\x1b[?2004h\x1b[2J\x1b[HREADY\n'+text+'\x1b['+cursor+'H',end='',flush=True)
def expect(keys):
    for ch in keys:
        assert msvcrt.getwch()==ch
print('LOADING',flush=True)
while not pathlib.Path('allow').exists():
    time.sleep(.02)
show('› Ask Codex to do anything\n\n  Model A · project','2;3')
expect('/model')
show('› /model\n\n  Model A · project','2;9')
expect('\r')
show('Select Model\n› 1. Model A\n  2. Model B\n↓\nenter select · esc back','3;1')
expect('\xe0P\xe0P')
show('Select Model\n↑\n  2. Model B\n› 3. Model C\nenter select · esc back','5;1')
expect('\r')
show('Select Reasoning Level for Model C\n› 1. Medium (default)\nenter select · s session · esc back','3;1')
expect('s')
show('› Ask Codex to do anything\n\n  Model C · project','2;3')
expect('hello')
show('› hello\n\n  Model C · project','2;8')
expect('\r')
print('\x1b[2J\x1b[HRECEIVED',flush=True)
input()
"""
        with patch('link.terminal.launch_argv',return_value=[sys.executable,'-u','-c',script]):
            self.click('[data-runtime=codex]')
            self.click('#model')
            self.assertFalse(self.js("$('model-options').children[1].disabled"))
            self.click('#model-options button:nth-child(2)')
            self.assertIn('model-b', self.js("$('model-name').textContent"))
            self.js('complete_open()')
            self.wait("active_screen?.writable && $('screen').textContent.includes('LOADING')")
            self.click('#model')
            self.click('#model-options button:nth-child(3)')
            self.assertIn('model-c',self.js("$('model-name').textContent"))
            self.js("$('compose').value='hello'; $('compose').dispatchEvent(new Event('input'))")
            self.click('#send')
            self.assertEqual(self.js("inputs.filter(i=>i.includes('hello') || i.includes('/model'))"), [])
            (Path(self._tmp.name)/'allow').touch()
            self.wait("!!window.resume_move")
            self.assertTrue(self.js("!$('compose').disabled && !$('compose').readOnly && $('model-panel').hidden"))
            self.assertIn('hello', self.js("$('pending-list').innerText"))
            self.js('resume_move()')
            self.wait("$('screen').textContent.includes('RECEIVED')")
            self.assertEqual(self.js("inputs.filter(i=>i.includes('hello') || i.includes('/model'))"), ['/model','hello'])
            self.assertEqual(self.js("$('model-name').textContent"), 'Model C')

    def test_preselection_cancel_and_changed_catalog_preserve_queued_message(self):
        from link.model_catalog import Catalog
        self.open_project()
        self.server.model_catalog = Catalog()
        self.server.model_catalog._rows = {'codex':[dict(id='default',model='base',stamp='one',models=['base','other'])]}
        self.js("""window.initial_api = api; window.sent=[];
            api=async(path,body)=>{
              if(path==='terminal/open') await new Promise(done=>window.finish_launch=done);
              if(path==='terminal/input') sent.push(body.data);
              return initial_api(path,body);
            }; run_action(refresh)""")
        self.wait("!!state.catalog")
        script = r"""print('\x1b[?2004hREADY\n› Ask Codex to do anything\n\n  base · project\x1b[2;3H',end='',flush=True); input()"""
        with patch('link.terminal.launch_argv',return_value=[sys.executable,'-u','-c',script]):
            self.click('[data-runtime=codex]')
            self.click('#model')
            self.click('#model-options button:nth-child(2)')
            self.click('#model')
            self.click('#model-nav button')
            self.assertEqual(self.js("$('model-name').textContent"),'base')
            self.click('#model')
            self.click('#model-options button:nth-child(2)')
            self.js("$('compose').value='keep me'; $('compose').dispatchEvent(new Event('input'))")
            self.click('#send')
            self.server.model_catalog._rows['codex'][0]['stamp'] = 'two'
            self.js('run_action(refresh)')
            self.wait("state.catalog.codex[0].stamp==='two'")
            self.js('finish_launch()')
            self.wait("active_screen?.writable && $('compose').value==='keep me'")
            self.assertEqual(self.js("sent.filter(x=>x.includes('keep me') || x.includes('/model'))"), [])
            self.assertIn('未发送',self.js("$('toast').innerText"))

    def test_independent_preselect_before_first_native_id(self):
        from link.model_catalog import Catalog
        self.open_project()
        script = str(Path(__file__).with_name('structured_fixture.py').resolve())
        with patch('link.terminal.launch_argv',return_value=[sys.executable,'-I',script,'codex']), \
                patch.dict('os.environ',{'CODEX_HOME':self._tmp.name}):
            (Path(self._tmp.name)/'models_cache.json').write_text('{"models":[{"slug":"new-model"}]}')
            self.server.model_catalog = Catalog()
            self.server.model_catalog.refresh('codex')
            self.js("""window.original_native=native_request; window.started=false;
              native_request=async(action,body)=>{
                if(action==='open' && !started){
                  window.started=true;
                  await new Promise(done=>window.release_native=done);
                }
                return original_native(action,body);
              }; run_action(refresh)""")
            self.wait("!!state.catalog")
            self.click('[data-independent=codex]')
            self.wait('!!window.release_native')
            self.click('#model')
            self.click('#model-options button')
            self.js("$('compose').value='first'; $('compose').dispatchEvent(new Event('input'))")
            self.click('#send')
            self.js('release_native()')
            self.wait("active_screen?.native?.model==='new-model' && $('transcript').innerText.includes('好的！')")
            self.assertEqual(self.texts('.chat-user .message-body'), ['first'])
            self.assertEqual(self.js('native_chats.size'),1)

    def test_preselect_claude_model_waits_for_prompt_and_keeps_draft(self):
        from link.model_catalog import Catalog
        self.open_project()
        self.server.model_catalog = Catalog()
        self.server.model_catalog._rows = {'claude':[dict(id='default',model='base',stamp='local',
                                                          custom=True,models=['base','other'])]}
        self.js("""window.original_api=api; api=async(path,body)=>{
          if(path==='terminal/open') await new Promise(done=>window.complete_open=done);
          return original_api(path,body);
        }; run_action(refresh)""")
        self.wait('!!state.catalog')
        script = r"""
import msvcrt
def show(text):
    print('\x1b[?2004h\x1b[2J\x1b[H────────\n❯ '+text+'\n────────\x1b[2;'+str(3+len(text))+'H',end='',flush=True)
show('')
for ch in '/model other':
    assert msvcrt.getwch()==ch
show('/model other')
assert msvcrt.getwch()=='\r'
print('\x1b[2J\x1b[H  ⎿  Set model to other\n────────\n❯\n────────\x1b[3;3H',end='',flush=True)
input()
"""
        with patch('link.terminal.launch_argv',return_value=[sys.executable,'-u','-c',script]):
            self.click('[data-runtime=claude]')
            self.js("$('compose').value='draft'; $('compose').dispatchEvent(new Event('input'))")
            self.click('#model')
            self.click('#model-options button:nth-child(2)')
            self.assertIn('/model other',self.js("$('fields').innerText"))
            self.click('#apply')
            self.wait("$('model-name').innerText==='other'")
            self.js('complete_open()')
            self.wait("active_screen?.queue.chat.model==='other' && !active_screen.queue.chat.wanted_model")
            self.assertEqual(self.js("$('compose').value"),'draft')
            self.assertEqual(self.texts('.chat-user'), [])

    def test_early_draft_preserved_on_failed_start(self):
        self.open_project()
        self.js("""api = () => new Promise((resolve,reject)=>{
          window.abort_start = ()=>reject(new Error('launch failed'));
        })""")
        self.click('[data-runtime=codex]')
        self.js("$('compose').value='keep'; $('compose').dispatchEvent(new Event('input'))")
        self.click('#send')
        self.js('abort_start()')
        self.wait("$('tools').innerText.includes('重试')")
        self.assertEqual(self.js("$('compose').value"), 'keep')
        self.assertTrue(self.js("$('send').disabled && !$('compose').disabled"))

    def test_late_open_keeps_focus_and_draft_on_original_tab(self):
        self.open_project()
        self.js("""window.before_start=api;
            api=async(path,body)=>{
              if (path==='terminal/open') await new Promise(done=>window.release_start=done);
              return before_start(path,body);
            }""")
        with patch('link.terminal.launch_argv', return_value=[sys.executable,'-u','-c',"print('READY');input()"]):
            self.click('[data-runtime=codex]')
            self.js("$('compose').value='original'; $('compose').dispatchEvent(new Event('input'))")
            self.click('.new')
            self.js('release_start()')
            self.wait('!opening && state.terminals.length===1')
            self.assertTrue(self.js("!current && $('start').checkVisibility()"))
            self.click('.leaf.codex')
            self.wait("active_screen?.writable && $('compose').value==='original'")
            self.assertEqual(self.js('tabs.length'), 1)

    def test_dsh_background_balance_is_labeled_separately(self):
        self.start_chat("print('READY');input()", 'dsh')
        self.js("""state.catalog={dsh:[
            {id:'default',model:'custom',label:'Local',models:['custom']},
            {id:'deepseek-official',model:'flash',label:'DeepSeek API',models:['flash'],quota:'余额 ¥42'}]};
            render_chat(active_screen)""")
        self.assertIn('DeepSeek',self.js("$('quota').innerText"))
        self.click('#quota')
        self.assertIn('DeepSeek API · 余额 ¥42', self.js("$('model-options').innerText"))
        self.assertIn('Local（当前） · 未提供额度接口', self.js("$('model-options').innerText"))

    def test_claude_proxy_model_needs_confirmed_echo(self):
        self.start_chat(r"""
import msvcrt
def prompt(text):
    print('\x1b[?2004h\x1b[2J\x1b[HREADY\n────────\n❯ ' + text + '\n────────\x1b[3;' +
          str(3+len(text))+'H',end='',flush=True)
prompt('')
name='/model other'
for ch in name:
    assert msvcrt.getwch()==ch
prompt(name)
assert msvcrt.getwch()=='\r'
print('\x1b[2J\x1b[HREADY\n  ⎿  Set model to other\n────────\n❯\n────────\x1b[4;3H',end='',flush=True)
input()
""", 'claude')
        self.js("""state.catalog={claude:[{id:'default',model:'base',models:['base','other'],custom:true}]};
            render_chat(active_screen)""")
        self.click('#model')
        self.click('#model-options button:nth-child(2)')
        self.wait("$('dialog').open")
        self.assertIn('/model other',self.js("$('fields').innerText"))
        self.click('#apply')
        self.wait("$('model-name').textContent==='other' && !active_screen.controlling")
        self.assertEqual(self.texts('.chat-user'), [])

    def test_early_submit_waits_for_cli_after_process_spawn(self):
        from link.model_catalog import Catalog
        self.open_project()
        self.server.model_catalog = Catalog()
        self.js('run_action(refresh)')
        self.wait('!!state.catalog')
        script = r"""
import pathlib,time
print('LOADING',flush=True)
while not pathlib.Path('allow').exists():
    time.sleep(.02)
print('\x1b[?2004h\x1b[2J\x1b[H────────\n❯\n────────\x1b[2;3H',end='',flush=True)
print('\x1b[2J\x1b[HRECEIVED',repr(input()),flush=True)
input()
"""
        with patch('link.terminal.launch_argv', return_value=[sys.executable, '-u', '-c', script]):
            self.click('[data-runtime=claude]')
            self.wait("active_screen?.writable && $('screen').textContent.includes('LOADING')")
            self.js("$('compose').value='wait'; $('compose').dispatchEvent(new Event('input'))")
            self.click('#send')
            self.wait("$('pending-list').innerText.includes('wait')",timeout=2)
            self.assertEqual(self.js("active_screen.queue.seq"), 0)
            (Path(self._tmp.name) / 'allow').touch()
            self.wait("$('screen').textContent.includes('RECEIVED')")
            self.assertIn('wait', self.js("$('screen').textContent"))

    def test_provider_menu(self):
        self.open_project()
        self.assertEqual(len(self.texts('[data-provider]')), 3)
        home = Path(self._tmp.name)
        (home / 'config.toml').write_text('model="base"\n[model_providers.work]\nname="Work"')
        script = "import sys; print('ARGS|' + '|'.join(sys.argv[1:])); input()"
        with patch.dict('os.environ', {'CODEX_HOME': str(home)}), \
                patch('link.terminal.launch_argv', return_value=[sys.executable, '-u', '-c', script]):
            self.click('[data-provider=codex]')
            self.wait("!!$('provider-choice')")
            self.js("$('provider-choice').value = 'provider:work'; $('provider-choice').onchange()")
            self.js("$('provider-model').value = 'work-model'")
            self.click('#apply')
            self.wait("$('transcript').innerText.includes('work-model') && !$('dialog').open")
            self.assertIn('待确认', self.js("$('session-provider').textContent"))
            self.assertEqual(self.server.terminals.list_terminals()[0]['selection']['provider'], 'work')
            self.click('.new')
            self.click('[data-runtime=codex]')
            self.wait("$('transcript').innerText.includes('ARGS|') && tabs.length === 2")
            self.assertNotIn('work-model', self.js("$('transcript').innerText"))
            self.server.terminals.set_read_only(self.js('current'), True)
            self.js('run_action(refresh)')
            self.wait("$('session-provider').disabled && $('compose').disabled")

    def start_provider_session(self, mode=''):
        from link import providers

        self.open_project()
        home = Path(self._tmp.name)
        for name in ('first', 'second'):
            env = dict(ANTHROPIC_BASE_URL='https://example.invalid/' + name,
                       ANTHROPIC_MODEL=name, ANTHROPIC_AUTH_TOKEN='fake')
            (home / (name + '.settings.json')).write_text(json.dumps({'env': env}))
        self.enterContext(patch.dict('os.environ', {'CLAUDE_CONFIG_DIR': str(home)}))
        routes = {c['model']: c['route'] for c in providers.catalog('claude') if c['id'] != 'default'}
        script = rf"""
import json, msvcrt, sys, time
from pathlib import Path
model = sys.argv[sys.argv.index('--model') + 1]
path = Path(sys.argv[sys.argv.index('--plugin-dir') + 1]) / 'status.json'
if model == 'second':
    time.sleep(0.8)
record = dict(model=model, session_id='{uuid.uuid4()}', source='resume' if '--resume' in sys.argv else 'startup',
              route={routes!r}[model], busy=model == 'first' and '{mode}' == 'waiting')
path.write_text(json.dumps(record))
print('READY', model)
if record['busy']:
    while not Path('reply').exists():
        time.sleep(.05)
    print('Final reply')
    while not Path('finish').exists():
        time.sleep(.05)
    record['busy'] = False
    path.write_text(json.dumps(record))
if model == 'first' and '{mode}' == 'menu':
    msvcrt.getwch()
    print('\x1b[2J\x1b[HEnter Confirm · Esc Cancel')
    msvcrt.getwch()
    print('\x1b[2J\x1b[HApproved')
while msvcrt.getwch() != '\x04':
    pass
print('\x1b[2J\x1b[HClosed')
"""
        self.enterContext(patch('link.terminal.launch_argv', return_value=[sys.executable, '-u', '-c', script]))
        self.click('[data-provider=claude]')
        self.wait("!!$('provider-choice')")
        self.js("$('provider-choice').value = 'settings:first'; $('provider-choice').onchange()")
        self.click('#apply')
        self.wait("$('transcript').innerText.includes('READY first') && !$('compose').disabled")

    def switch_provider(self):
        self.click('#session-provider')
        self.wait("!!$('provider-choice')")
        self.js("$('provider-choice').value = 'settings:second'; $('provider-choice').onchange()")
        self.click('#fields input[type=checkbox]')
        self.click('#apply')

    def test_switch_keeps_draft(self):
        self.start_provider_session()
        self.js("$('compose').value = 'unsent'; $('compose').dispatchEvent(new Event('input'))")
        before = self.js('tabs.slice()')
        self.click('#session-provider')
        self.wait("!!$('provider-choice')")
        self.assertEqual(self.js("$('apply').textContent"), '完成')
        self.click('#apply')
        self.wait("!$('dialog').open")
        self.assertEqual(self.server.terminals.list_terminals()[0]['request_id'], '')
        self.switch_provider()
        self.wait("$('compose').disabled && $('tools').innerText.includes('正在切换')")
        self.wait("$('transcript').innerText.includes('READY second') && !$('compose').disabled")
        self.assertEqual(self.js('tabs'), before)
        self.assertEqual(self.js("$('compose').value"), 'unsent')
        self.assertIn('READY first', self.js("$('transcript').innerText"))
        self.assertEqual(self.server.terminals.list_terminals()[0]['seq'], 0)

    def test_switch_reads_current_terminal_menu(self):
        self.start_provider_session('menu')
        self.click('#show-terminal')
        self.js("active_screen.term.paste('x')")
        self.wait("$('screen').innerText.includes('Esc Cancel')")
        self.switch_provider()
        self.wait("$('problem').innerText.includes('授权')")
        self.click('#cancel')
        self.click('#show-chat')
        self.wait("active_screen.menu")
        self.click('#show-terminal')
        self.js("active_screen.term.paste('x')")
        self.wait("$('screen').innerText.includes('Approved')")
        self.switch_provider()
        self.wait("$('screen').innerText.includes('READY second')")

    def test_switch_includes_replies_during_wait(self):
        self.start_provider_session('waiting')
        self.switch_provider()
        self.wait("$('tools').innerText.includes('取消等待')")
        self.js("$('tools').querySelector('button').click()")
        self.wait("$('tools').innerText.includes('已取消') && !$('compose').disabled")
        self.assertFalse(self.js('active_screen.retiring'))
        self.switch_provider()
        self.wait("$('tools').innerText.includes('取消等待')")
        (Path(self._tmp.name) / 'reply').touch()
        self.wait("$('transcript').innerText.includes('Final reply')")
        (Path(self._tmp.name) / 'finish').touch()
        self.wait("$('transcript').innerText.includes('READY second')")
        self.assertIn('Final reply', self.js("$('transcript').innerText"))

    def test_attach_defaults_to_resume_in_selected_project(self):
        self.open_project()
        other = Path(self._tmp.name) / 'other'
        other.mkdir()
        pid = ui.workspace.add_project(self.store, str(other))['project_id']
        self.js('run_action(refresh)')
        self.wait('state.cli_projects.length === 2')
        self.click('#external')
        self.assertTrue(self.js("!!document.querySelector('#fields input:required')"))
        self.js(f"document.querySelector('#fields select').value = '{pid}'")
        self.js("document.querySelectorAll('#fields select')[1].value = 'codex'")
        self.js("document.querySelector('#fields input').value = 'wrong'")
        session_id = str(uuid.uuid4())
        script = "import sys; print('|'.join(sys.argv[1:])); input()"
        with patch('link.terminal.launch_argv', return_value=[sys.executable, '-u', '-c', script]):
            self.click('#apply')
            self.wait("document.querySelector('#problem').textContent.includes('UUID')")
            self.assertEqual(self.server.terminals.list_terminals(), [])
            self.js(f"document.querySelector('#fields input').value = ' {session_id} '")
            self.click('#apply')
            self.wait("!document.querySelector('#dialog').open && !!document.querySelector('.xterm-rows')")
            self.wait(f"document.querySelector('.xterm-rows').textContent.includes('resume|{session_id}')")
        self.assertTrue(self.js(f"project_id === '{pid}' && !!document.querySelector('.tab.codex.selected')"))
        self.assertEqual(sessions.list_sessions(self.store), [])

    def test_attach_running_window_uses_ticket_without_opening_terminal(self):
        self.open_project()
        self.click('#attach')
        self.assertTrue(self.js("!!document.querySelector('#attach-live')"))
        self.js("document.querySelectorAll('#fields select')[1].value = 'dsh'")
        self.click('#attach-live')
        self.assertFalse(self.js("!!document.querySelector('#fields input:enabled')"))
        self.click('#apply')
        self.wait("!!document.querySelector('#fields textarea')")
        prompt = self.js("document.querySelector('#fields textarea').value")
        ticket = prompt.split(' join ')[1].split()[0]
        agent = sessions.join_session(self.store, ticket, {'DSH_SESSION_ID': 'original'}, Path(self._tmp.name))
        self.assertIsNone(agent['terminal_id'])
        self.assertEqual(self.server.terminals.list_terminals(), [])

    def test_dsh_restart_uses_visible_exit_hint(self):
        self.open_project()
        session_id = str(uuid.uuid4())
        script = f"print('Resume with the command below:\\ndsh-tui --resume {session_id}')"
        manager = self.server.terminals
        list_terminals = manager.list_terminals
        with patch.object(manager, 'list_terminals',
                          side_effect=lambda: [dict(item, can_resume=False) for item in list_terminals()]), \
                patch.object(manager, 'resume_session_id', return_value=''):
            with patch('link.terminal.launch_argv', return_value=[sys.executable, '-u', '-c', script]):
                self.click('[data-runtime=dsh]')
                self.wait("document.querySelector('#foot').textContent.includes('进程已退出')")
                self.wait("document.querySelector('#tools').textContent.includes('重启并恢复会话')")
            script = "import sys; print('|'.join(sys.argv[1:])); input()"
            with patch('link.terminal.launch_argv', return_value=[sys.executable, '-u', '-c', script]):
                self.js("[...document.querySelectorAll('#tools button')]"
                        ".find(button => button.textContent === '重启并恢复会话').click()")
                self.wait("document.querySelector('.xterm-rows').textContent.includes('--resume|')")
            self.assertFalse(self.js("document.querySelector('#dialog').open"))
            self.assertIn('--resume|' + session_id, self.js("document.querySelector('.xterm-rows').textContent"))

    def open_add_project(self):
        self.start_ui()
        self.page = cdp.CDPPage(cdp.find_page(self.port, '', timeout=10), timeout=10)
        self.addCleanup(self.page.close)
        self.page.send('Page.navigate', {'url': self.server.workspace_url})
        self.wait("document.querySelectorAll('.runtime').length === 3")
        self.click('#pick')

    def open_project(self):
        self.open_add_project()
        self.js("document.querySelector('#fields input').value = " + json.dumps(self._tmp.name))
        self.click('#apply')
        self.wait("!document.querySelector('#dialog').open && !!document.querySelector('.root')")

    def test_browse_project_folder_then_add(self):
        self.open_add_project()
        folder = Path(self._tmp.name) / '项目 a'
        folder.mkdir()
        with patch.object(ui.workspace, 'pick_project_folder',
                          side_effect=[str(folder), '']) as pick:
            self.click('#browse-project-folder')
            self.wait("document.querySelector('#fields input').value === " + json.dumps(str(folder)))
            self.click('#browse-project-folder')
            self.wait("!document.querySelector('#browse-project-folder').disabled")
            self.assertEqual(self.js("document.querySelector('#fields input').value"), str(folder))
            self.assertEqual(pick.call_count, 2)
        self.click('#apply')
        self.wait("!document.querySelector('#dialog').open && !!document.querySelector('.root')")
        self.assertEqual(next(iter(ui.workspace.projects(self.server.store).values()))['root'], str(folder))

    def test_browse_project_reports_stale_service(self):
        self.open_add_project()
        self.js("""
            const original_fetch = window.fetch;
            let fail_mode = 'old';
            window.fetch = (url, options) => {
              if (url !== '/api/project/pick') return original_fetch(url, options);
              if (fail_mode === 'old') return Promise.resolve(new Response('Not found', {status: 404}));
              return Promise.reject(new TypeError('Failed to fetch'));
            };
        """)
        self.click('#browse-project-folder')
        self.wait("document.querySelector('#problem').textContent.includes('版本')")
        self.js("fail_mode = 'offline'")
        self.click('#browse-project-folder')
        self.wait("document.querySelector('#problem').textContent.includes('托盘')")
        self.js("""
            window.fetch = (url, options) => {
              if (url === '/api/workspace') return Promise.reject(new TypeError('Failed to fetch'));
              return original_fetch(url, options);
            };
            run_action(refresh);
        """)
        self.wait("document.querySelector('#router-switch').textContent.includes('工作台已断开')")

    def test_switch_during_long_paste(self):
        self.open_project()
        argv = [sys.executable, '-u', '-c',
                "import pathlib; print('READY'); pathlib.Path('text').write_text(input(), encoding='utf-8')"]
        with patch('link.terminal.launch_argv', return_value=argv):
            self.click('[data-runtime=codex]')
            self.wait("document.querySelector('#foot').textContent.includes('可输入')")
            self.wait("document.querySelector('.xterm-rows').textContent.includes('READY')")
            self.js(r"""active_screen.term.paste('x'.repeat(2300)); document.querySelector('.new').click()""")
            self.click('.leaf.codex')
            self.wait("document.querySelector('#foot').textContent.includes('可输入')")
            self.js(r"""active_screen.term.paste('end\r')""")
            self.wait("document.querySelector('#foot').textContent.includes('已退出')")
            self.wait("document.querySelector('#tools').textContent.includes('重启并恢复会话')")
        self.assertEqual((Path(self._tmp.name) / 'text').read_text(), 'x' * 2300 + 'end')

    def start_chat(self, script, runtime='codex'):
        self.open_project()
        with patch('link.terminal.launch_argv', return_value=[sys.executable, '-u', '-c', script]):
            self.click('[data-runtime=' + runtime + ']')
            self.wait("document.querySelector('.xterm-rows').textContent.includes('READY')")
        self.assertTrue(self.js("document.querySelector('#compose')?.checkVisibility() === true"))
        self.wait("!$('compose').disabled")

    def test_independent_claude_uses_shared_views_and_resumes_same_session(self):
        from link import providers
        self.open_project()
        root = Path(self._tmp.name)
        (root / 'settings.json').write_text('{"model":"claude-test"}', encoding='utf-8')
        self.enterContext(patch.dict('os.environ', CLAUDE_CONFIG_DIR=str(root)))
        self.enterContext(patch.dict('os.environ', TEST_ROUTE=providers.catalog('claude')[0]['route']))
        script = str(Path(__file__).with_name('structured_fixture.py').resolve())
        with patch('link.terminal.launch_argv', return_value=[sys.executable, '-I', script, 'claude']):
            self.click('[data-independent=claude]')
            self.wait("active_screen?.native && active_screen.writable")
        sid = self.js("active_screen.native.sid")
        self.assertTrue(self.js("$('views').checkVisibility() && $('show-chat').getAttribute('aria-pressed')==='true'"))
        self.assertTrue(self.js("$('show-terminal').disabled && $('show-terminal').title.includes('首轮')"))
        self.js("$('compose').value='hello'; $('compose').dispatchEvent(new Event('input'))")
        self.click('#send')
        self.wait("!!active_screen.native.card")
        self.assertTrue(self.js("$('show-terminal').disabled"))
        self.click('#request-card button')
        self.wait("active_screen.native.capabilities.resume && !$('show-terminal').disabled")
        self.assertNotIn('转到终端', self.js("$('tools').innerText"))
        self.js("$('compose').value='draft'; $('compose').dispatchEvent(new Event('input'))")
        self.click('#show-terminal')
        self.wait("$('dialog').open")
        self.click('#cancel')
        self.assertEqual(self.js("active_screen.native.sid"), sid)
        self.assertEqual(self.server.terminals.list_terminals(), [])
        # 模拟 Claude 终端插件报告从 --resume 恢复的原会话，走完整的身份和供应商校验。
        cli = [sys.executable, '-u', '-c', """
import json, os, sys
from pathlib import Path
folder = Path(sys.argv[sys.argv.index('--plugin-dir') + 1])
record = dict(session_id=sys.argv[sys.argv.index('--resume') + 1], source='resume',
              route=os.environ['TEST_ROUTE'], model='claude-test', busy=False)
(folder / 'status.json').write_text(json.dumps(record), encoding='utf-8')
print('READY')
input()
"""]
        with patch('link.terminal.launch_argv', return_value=cli):
            self.click('#show-terminal')
            self.click('#apply')
            self.wait("active_screen?.term && active_screen.writable && !$('dialog').open")
        self.assertEqual(self.server.terminals._get(self.js("current")).resume_id, sid)
        self.assertTrue(self.js("$('show-terminal').getAttribute('aria-pressed')==='true' && !$('screen').inert"))
        self.click('#show-chat')
        self.assertEqual(self.js("$('compose').value"), 'draft')
        self.assertTrue(self.js("$('transcript').innerText.includes('Hi!')"))
        self.click('#show-terminal')
        self.assertTrue(self.js("!$('screen').inert && !$('dialog').open && !native_chats.size"))
        self.assertEqual(len(self.server.terminals.list_terminals()), 1)

    def test_independent_codex_roundtrip_with_permission_and_reload(self):
        self.open_project()
        script = str(Path(__file__).with_name('structured_fixture.py').resolve())
        with patch('link.terminal.launch_argv', return_value=[sys.executable, '-I', script, 'codex']), \
                patch.dict('os.environ', {'CODEX_HOME': self._tmp.name}):
            self.click('[data-independent=codex]')
            self.wait("active_screen?.independent && active_screen.writable")
            self.js("$('compose').value='你好'; $('compose').dispatchEvent(new Event('input'))")
            self.click('#send')
            self.wait("$('transcript').innerText.includes('好的！')")
            self.assertEqual(self.texts('.chat-user .message-body'), ['你好'])
            self.js("$('compose').value='permission'; $('compose').dispatchEvent(new Event('input'))")
            self.click('#send')
            self.wait("$('request-card').innerText.includes('echo ok') && $('compose').disabled")
            self.assertFalse(self.js("$('stop-turn').hidden"))
            self.js("active_screen.effort='obsolete'; apply_native(active_screen,active_screen.native)")
            self.assertFalse(self.js("!!active_screen.effort"))
            self.click('#request-card button:last-child')
            self.wait("$('request-card').hidden && !!document.querySelector('.chat-tool') && !active_screen.busy")
            self.assertIn('denied', self.js("$('transcript').textContent"))
            self.page.send('Page.reload')
            self.wait("!!window.document.querySelector('.chat-tool')")
            self.assertIn('好的！', self.js("$('transcript').innerText"))
            self.assertEqual(self.server.terminals.list_terminals(), [])

    def test_independent_copy_cannot_reload_into_active_owner(self):
        self.open_project()
        script = str(Path(__file__).with_name('structured_fixture.py').resolve())
        with patch('link.terminal.launch_argv', return_value=[sys.executable, '-I', script, 'codex']), \
                patch.dict('os.environ', {'CODEX_HOME': self._tmp.name}):
            self.click('[data-independent=codex]')
            self.wait("active_screen?.independent && active_screen.writable")
            self.page.send('Runtime.evaluate', dict(expression="window.copy_tab = window.open(location.href)",
                                                    userGesture=True))
            self.assertTrue(self.js("!!copy_tab"))
            self.addCleanup(self.js, "copy_tab.close()")
            self.wait("!!copy_tab.document.querySelector('.root')")
            with self.subTest(navigation='navigate'):
                self.assertIsNone(self.js("copy_tab.sessionStorage.getItem('link_native_owner')"))
            # 模拟浏览器复制标签时连同旧标识一起恢复，并将此次导航标为刷新。
            self.js("""copy_tab.sessionStorage.setItem('link_native_owner', native_owner);
                       copy_tab.location.reload()""")
            self.wait("""copy_tab.performance.getEntriesByType('navigation')[0]?.type === 'reload' &&
                         !!copy_tab.document.querySelector('.root')""")
            self.js("copy_tab.native_request('list').then(result => window.copied_chats = result.chats)")
            self.wait("'copied_chats' in window")
            self.assertEqual([], self.js("copied_chats"))
            self.assertIsNone(self.js("copy_tab.sessionStorage.getItem('link_native_owner')"))
            self.assertTrue(self.js("active_screen.writable && native_chats.size === 1"))

    def test_independent_recovers_initial_response_lost(self):
        self.open_project()
        script = str(Path(__file__).with_name('structured_fixture.py').resolve())
        with patch('link.terminal.launch_argv', return_value=[sys.executable, '-I', script, 'codex']), \
                patch.dict('os.environ', {'CODEX_HOME': self._tmp.name}):
            self.js("""
              const request_before_drop = native_request;
              native_request = async (action,body) => {
                const reply = await request_before_drop(action,body);
                if (action === 'open') {
                  window.owner_before_response = sessionStorage.getItem('link_native_owner');
                  throw new Error('Response lost');
                }
                return reply;
              };
            """)
            self.click('[data-independent=codex]')
            self.wait("'owner_before_response' in window")
            self.assertTrue(self.js("window.owner_before_response === native_owner"))
            self.wait("active_screen?.independent && active_screen.writable")
            self.assertEqual(1,self.js("native_chats.size"))

    def test_independent_reload_during_handshake(self):
        from link.structured import Chat
        self.open_project()
        script = str(Path(__file__).with_name('structured_fixture.py').resolve())
        entered, release = threading.Event(), threading.Event()
        start = Chat.start

        def delayed_start(chat, target):
            entered.set()
            release.wait(10)
            return start(chat, target)

        with patch('link.terminal.launch_argv', return_value=[sys.executable, '-I', script, 'codex']), \
                patch.dict('os.environ', {'CODEX_HOME': self._tmp.name}), patch.object(Chat, 'start', delayed_start):
            self.click('[data-independent=codex]')
            try:
                self.assertTrue(entered.wait(5))
                self.page.send('Page.reload')
                self.wait("typeof native_reload !== 'undefined' && native_reload")
            finally:
                release.set()
            self.wait("active_screen?.independent && active_screen.writable")
            self.assertEqual(1,self.js("native_chats.size"))

    def test_chat_and_terminal_use_same_process(self):
        self.start_chat(r"""
print('READY')
for i in range(1, 4):
    line = input()
    print('\x1b[32mReply', i, line.upper(), '<b>ok</b>\x1b[0m')
""")
        before = self.server.terminals.list_terminals()[0]['pid']
        self.js("$('compose').value = 'hello'; $('compose').dispatchEvent(new Event('input'))")
        self.click('#send')
        # 终端可能分块送达同一行，等到消息尾部再检查转义。
        self.wait("$('chat').innerText.includes('Reply 1 HELLO <b>ok</b>')")
        self.assertEqual(self.texts('.chat-user .message-body'), ['hello'])
        self.assertFalse(self.js("!!$('chat').querySelector('.message-body b')"))
        self.js("$('compose').value = 'next'; $('compose').dispatchEvent(new Event('input'))")
        self.click('#show-terminal')
        self.assertFalse(self.js("$('compose').checkVisibility()"))
        self.assertTrue(self.js("$('screen').checkVisibility({visibilityProperty:true})"))
        self.js(r"active_screen.term.paste('terminal\r')")
        self.wait("document.querySelector('.xterm-rows').textContent.includes('Reply 2 TERMINAL')")
        self.click('#show-chat')
        self.wait("$('chat').innerText.includes('Reply 2 TERMINAL')")
        self.assertEqual(self.js("$('compose').value"), 'next')
        self.js("$('compose').dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', isComposing:true}))")
        self.assertEqual(self.js("$('compose').value"), 'next')
        self.js("$('compose').dispatchEvent(new KeyboardEvent('keydown', {key:'Enter'}))")
        self.wait("$('chat').innerText.includes('Reply 3 NEXT') && $('compose').disabled")
        self.assertEqual([t['pid'] for t in self.server.terminals.list_terminals()], [before])

    def test_chat_draft_and_read_only_are_per_terminal(self):
        self.start_chat("print('READY');input()")
        self.js("$('compose').value = 'private'; $('compose').dispatchEvent(new Event('input'))")
        self.click('.new')
        with patch('link.terminal.launch_argv', return_value=[sys.executable, '-u', '-c', "print('SECOND');input()"]):
            self.click('[data-runtime=dsh]')
            self.wait("$('chat').innerText.includes('SECOND')")
        self.assertEqual(self.js("$('compose').value"), '')
        self.assertNotIn('READY', self.js("$('chat').innerText"))
        tid = self.server.terminals.list_terminals()[0]['terminal_id']
        self.server.terminals.set_read_only(tid, True)
        # ConPTY 启动时可能已收到 xterm 的设备属性和焦点应答。只读后不应再有写入。
        locked_seq = self.server.terminals.info(tid)['seq']
        self.click('.leaf.codex')
        self.wait("$('chat').innerText.includes('READY') && $('compose').disabled && $('send').disabled")
        self.assertEqual(self.js("$('compose').value"), 'private')
        self.assertTrue(self.js("$('model').disabled"))
        self.click('#model')
        self.click('#send')
        self.assertEqual(self.server.terminals.info(tid)['seq'], locked_seq)
        self.server.terminals.set_read_only(tid, False)
        self.wait("!$('compose').disabled && !$('send').disabled")

    def test_foreground_workspace_can_use_same_codex_session(self):
        # 同一个 CLI 留在旧页面时，新页面应能接手输入，旧页面的草稿不应发给终端。
        self.start_chat(r"""
import msvcrt
def show(text, cursor):
    print('\x1b[?2004h\x1b[2J\x1b[HREADY\n' + text + '\x1b[' + cursor + 'H', end='', flush=True)
def expect(keys):
    for key in keys:
        actual = msvcrt.getwch()
        assert actual == key, (repr(actual), repr(key))
footer = '\n\n  GPT-6.2 Sol medium · ~\\work\n  ? for shortcuts'
def prompt():
    show('  Your 2026 Codex Recap\n\n› Watch now\n  Don’t ask again for 2026\n\n'
         '  ↑↓ choose · enter select · esc dismiss · type to continue\n\n\n› Ask Codex to do anything' + footer, '10;3')
prompt()
expect('/model')
show('› /model' + footer, '2;9')
expect('\r')
show('Select Model and Effort\n› 1. Model A   First\nenter select · esc back', '4;1')
expect('\x1b')
prompt()
input()
""")
        self.wait("!$('model').disabled")
        self.js("$('compose').value='draft'; $('compose').dispatchEvent(new Event('input'))")
        first = self.page
        target = first.send('Target.createTarget', {'url': 'about:blank'})
        self.addCleanup(first.send, 'Target.closeTarget', target)
        second = self.page = cdp.CDPPage(cdp.find_page(self.port, 'about:blank'))
        self.addCleanup(second.close)
        second.send('Page.navigate', {'url': self.server.workspace_url})
        self.wait("document.hasFocus() && !!document.querySelector('.leaf.codex')")
        self.click('.leaf.codex')
        self.wait("$('foot').innerText.includes('可输入') && !$('model').disabled", 12)
        self.assertTrue(first.evaluate("$('compose').disabled && $('model').disabled"))
        self.assertEqual(self.js("$('compose').value"), '')
        self.click('#model')
        self.wait("$('model-options').innerText.includes('Model A') && !$('close-model').disabled")
        self.click('#close-model')
        self.wait("$('model-panel').hidden && !$('compose').disabled && !active_screen.controlling")
        self.page = first
        first.send('Page.bringToFront')
        self.wait("!$('compose').disabled && !$('model').disabled", 12)
        self.assertEqual(self.js("$('compose').value"), 'draft')
        self.assertTrue(second.evaluate("$('compose').disabled && $('model').disabled"))

    def test_codex_provider_footer_displays_model(self):
        self.start_chat("print('READY');input()")
        sid = str(uuid.uuid4())
        self.show_cli_panel('\x1b[?2004h› Ask Codex to do anything\n\n  ' + sid +
                            ' · glm-5\n  ? for shortcuts\x1b[1;3H')
        self.wait("!$('model').disabled")
        self.assertEqual(self.js("$('model-name').textContent"), 'glm-5')

    def test_codex_account_quota_without_terminal_input(self):
        self.account_quota.return_value = '本周 剩余 51%'
        self.start_chat("print('READY');input()")
        self.show_cli_panel('\x1b[?2004h› Ask Codex to do anything\n\n  GPT-6.2 Sol medium · ~\\work\n  ? for shortcuts\x1b[1;3H')
        self.wait("!$('model').disabled")
        tid = self.server.terminals.list_terminals()[0]['terminal_id']
        seq = self.server.terminals.info(tid)['seq']
        self.wait("$('quota').innerText.includes('51%') && $('model-panel').hidden")
        self.assertTrue(self.js("$('quota').matches('[role=status]') && $('quota').tabIndex < 0 && !$('quota').querySelector('svg')"))
        self.assertNotIn('点击', self.js("$('quota').title"))
        self.assertEqual(self.js("QUOTA_REFRESH_MS"), 60000)
        self.assertTrue(self.js("active_screen.queue.chat.quota_due - performance.now() > 55000"))
        # 点击纯文本不查询、不弹窗。到期时才自动读取新的数值。
        self.click('#quota')
        self.assertTrue(self.js("$('model-panel').hidden && !active_screen.reading_quota && !$('quota').onclick"))
        self.account_quota.return_value = '5 小时 剩余 87% · 本周 剩余 50%'
        self.js("active_screen.queue.chat.quota_due = 0")
        self.wait("$('quota').innerText.includes('87%') && $('quota').innerText.includes('50%')")
        self.assertTrue(self.js("$('model-panel').hidden && !$('compose').disabled && !$('model').disabled"))
        self.assertEqual(self.server.terminals.info(tid)['seq'], seq)
        self.assertEqual(self.account_quota.call_count, 2)

    def test_codex_quota_failure_does_not_interrupt_new_input(self):
        started = threading.Event()
        resume = threading.Event()
        self.addCleanup(resume.set)

        def slow_query():
            started.set()
            resume.wait(5)
            return ''

        self.account_quota.side_effect = slow_query
        self.start_chat("print('READY');input()")
        self.show_cli_panel('\x1b[?2004h› Ask Codex to do anything\n\n  GPT-6.2 Sol medium · ~\\work\n  ? for shortcuts\x1b[1;3H')
        self.wait("!$('model').disabled")
        self.js("active_screen.queue.chat.quota_due = 0")
        self.assertTrue(started.wait(4))
        self.assertTrue(self.js("!$('compose').disabled && !$('model').disabled && $('quota').innerText.includes('查询中')"))
        self.js("$('compose').value='new'; $('compose').dispatchEvent(new Event('input'))")
        tid = self.server.terminals.list_terminals()[0]['terminal_id']
        seq = self.server.terminals.info(tid)['seq']
        resume.set()
        self.wait("!active_screen.reading_quota && !$('send').disabled")
        self.assertEqual(self.js("$('compose').value"), 'new')
        self.assertEqual(self.server.terminals.info(tid)['seq'], seq)

    def test_quota_never_types_into_an_idle_prompt(self):
        self.start_chat("print('READY');input()")
        prompts = {
            'codex': '› Ask Codex to do anything\n\n  GPT-6.2 Sol medium · ~\\work\n  ? for shortcuts\x1b[1;3H',
            'dsh': '  ╭────────────╮\n  ⌸ ❯          ⛶\n  ╰────────────╯\n  glm-5 · high\x1b[2;7H',
            'claude': '─────────\n❯ \n─────────\x1b[2;3H',
        }
        tid = self.server.terminals.list_terminals()[0]['terminal_id']
        for runtime, prompt in prompts.items():
            self.js("active_screen.runtime=" + json.dumps(runtime))
            self.show_cli_panel('\x1b[?2004h' + prompt)
            self.wait("active_screen.control_prompt === ''")
            self.js("active_screen.queue.chat.quota_due=0; refresh_quota()")
            self.wait("!active_screen.reading_quota")
            self.assertFalse(self.js("!!active_screen.controlling"), runtime)
            self.assertEqual(self.server.terminals.info(tid)['seq'], 0, runtime)

    def test_launch_art_and_usage_are_not_messages(self):
        self.start_chat("print('READY');input()", 'dsh')
        splash = '  ▒▒███▓  ▒█\n ██▓  ██▒\n  glm-5.3-flash\n  C:\\project\n  提示：/tips\n'
        box = '\n  ╭────── Demo ──╮\n  ⌸ ❯ INSERT       ⛶\n  ╰──────────────╯\n  glm-5 · max'
        self.show_cli_panel(splash + '  DeepSeek 余额 ¥66.53 · 可用\n  刚刚从 Codex 过来？/migrate 来快速迁移' + box)
        self.wait("$('screen').textContent.includes('66.53')")
        self.assertEqual(self.texts('.chat-agent'), [])
        self.show_cli_panel(splash + '  ❯ 你好\n  ● 中文回答\n  DeepSeek 余额 ¥66.53 · 可用\n'
                             '  刚刚从 Codex 过来？ /migrate 来快速迁移' + box)
        self.wait("$('transcript').textContent.includes('中文回答')")
        self.assertEqual(self.texts('.chat-agent .message-body'), ['中文回答'])
        self.assertNotIn('66.53', self.js("$('quota').textContent"))
        self.js("active_screen.runtime='claude'")
        self.show_cli_panel('❯ 你好\n● 你好！\n❯ /usage\n  ⎿  Settings dialog dismissed\n────────\n❯\n────────')
        self.wait("$('transcript').textContent.includes('你好！')")
        self.assertEqual(self.texts('.chat-user .message-body'), ['你好'])
        self.assertEqual(self.texts('.chat-agent .message-body'), ['你好！'])
        self.js("note_manual_command(active_screen,'/usage');render_chat(active_screen)")
        self.assertEqual(self.texts('.chat-user .message-body'), ['你好','/usage'])

    def test_record_identity_and_late_delivery(self):
        self.start_chat("print('READY');input()")
        self.js("""
          const answer={id:'a',role:'agent',text:'原答复'}, user={id:'u',role:'user',text:'你好'};
          const session={status:'ready',sid:'one',version:'v1'};
          apply_record(active_screen,{...session,turns:[user,answer]});
          active_screen.queue.chat.pending.push({...user,id:'sending'});
          apply_record(active_screen,{...session,turns:[user,answer]});
        """)
        self.assertEqual(self.texts('.chat-user .message-body'), ['你好','你好'])
        self.js("apply_record(active_screen,{...session,turns:[user,answer,{...user,id:'u2'}]})")
        self.assertEqual(self.texts('.chat-user .message-body'), ['你好','你好'])
        self.js("""
          active_screen.queue.chat.sent=['旧输入'];
          active_screen.control_prompt='';
          apply_record(active_screen,{status:'unavailable',reason:'会话变更',detached:true});
        """)
        self.assertEqual('',self.js("$('transcript').textContent"))
        self.assertTrue(self.js("$('compose').disabled"))
        self.assertTrue(self.js("$('model').disabled && !can_control(active_screen)"))
        self.assertEqual([],self.js("active_screen.queue.chat.sent"))
        self.js("apply_record(active_screen,{...session,turns:[user,answer]})")
        self.assertIn('原答复', self.js("$('transcript').textContent"))
        self.js("apply_record(active_screen,{status:'unavailable',reason:'身份已变化',sid:'two'})")
        self.assertNotIn('原答复', self.js("$('transcript').textContent"))
        self.assertIn('身份已变化',self.js("$('chat-status').textContent"))

    def test_composer_queue_drafts_ime_and_attachments(self):
        self.start_chat("print('READY');input()")
        self.js("""
          const input=$('compose');
          input.value='草稿'; input.dispatchEvent(new Event('input'));
          input.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',isComposing:true}));
        """)
        self.assertEqual(self.js("active_screen.queue.seq"), 0)
        self.assertIsNone(self.js("localStorage.getItem('link_chat_draft:'+current)"))
        self.click('#chat-actions')
        self.click('#fields input[type=checkbox]')
        self.click('#apply')
        self.wait("JSON.parse(localStorage.getItem('link_chat_draft:'+current))?.draft==='草稿'")
        self.js("active_screen.busy=true;update_composer(active_screen)")
        self.click('#send')
        self.assertIn('草稿',self.js("$('pending-list').textContent"))
        self.click('.queued button')
        self.assertEqual(self.js("input.value"), '草稿')
        self.js("""
          const buffer=new DataTransfer();
          buffer.items.add(new File(['first line'], 'example.txt',{type:'text/plain'}));
          input.dispatchEvent(new ClipboardEvent('paste',{clipboardData:buffer,cancelable:true}));
        """)
        self.wait("$('attachments').innerText.includes('example.txt')")
        self.assertEqual(self.js("composed_text(active_screen.queue.chat)"), '文件 example.txt\nfirst line\n\n草稿')
        self.click('.attachment button:last-child')
        self.assertEqual(self.js("input.value"), '草稿')
        self.click('#chat-actions')
        self.click('#fields input[type=checkbox]')
        self.click('#apply')
        self.assertIsNone(self.js("localStorage.getItem('link_chat_draft:'+current)"))

    def test_unknown_menu_and_explicit_stop_are_separate(self):
        self.start_chat("print('READY');input()")
        self.show_cli_panel('Trust this directory? [y/N]')
        self.wait("$('screen').textContent.includes('directory')")
        self.assertTrue(self.js("$('compose').disabled"))
        self.show_cli_panel('授权操作\n› 1. Allow\n  2. Deny\n  Enter to confirm · Esc to cancel')
        self.wait("!$('request-card').hidden && $('compose').disabled")
        self.assertIn('Deny', self.js("$('request-card').innerText"))
        self.js("""
          const current_question = active_screen.question;
          const changed_question = terminal_question(active_screen,
            ['执行另一操作','  1. Allow','› 2. Deny','  Enter to confirm · Esc to cancel']);
        """)
        self.assertNotEqual(self.js('current_question.prompt'), self.js('changed_question.prompt'))
        self.show_cli_panel('Continue? Enter to confirm · Esc to cancel')
        self.wait("$('request-card').innerText==='到终端操作'")
        self.assertEqual(self.js('active_screen.queue.seq'),0)
        self.show_cli_panel('Working · esc to interrupt')
        self.wait("!$('stop-turn').hidden")
        self.click('#stop-turn')
        self.wait("active_screen.queue.seq === 1")
        self.click('#stop-turn')
        self.assertEqual(self.js("active_screen.queue.seq"),1)

    def test_transcript_rendering_repeat_code_and_search(self):
        self.start_chat("print('READY');input()")
        body = '## 标题\n\n~~~js\n  /usage\n❯ ▓▒ /migrate\n  <script>alert(1)</script>\n~~~'
        turns = [dict(id=str(i), role=r, text=t) for i, (r,t) in enumerate([
            ('user', '你好'), ('agent', body), ('user', '你好'), ('agent', '结尾'),
            ('tool', 'run'), ('tool', 'read'), ('progress', '进行中')])]
        self.js("apply_record(active_screen," + json.dumps(dict(status='ready', turns=turns, sid='id',
                usage={'input_tokens': 12}, version='v1')) + ")")
        self.assertEqual(self.texts('.chat-user .message-body'), ['你好', '你好'])
        self.assertEqual(self.js("$('transcript').querySelector('pre code').textContent"), body.split('~~~js\n')[1][:-3])
        self.assertFalse(self.js("!!$('transcript').querySelector('script')"))
        self.click('.tool-batch')
        self.assertEqual(2, self.js("document.querySelectorAll('.chat-tool details[open]').length"))
        self.click('.tool-batch')
        self.assertEqual(0, self.js("document.querySelectorAll('.chat-tool details[open]').length"))
        self.click('#find-chat')
        self.js("$('chat-query').value='你好';$('chat-query').dispatchEvent(new Event('input'))")
        self.assertIn('2',self.js("$('match-count').textContent"))
        self.click('.chat-agent .reply')
        self.assertIn('标题', self.js("$('compose').value"))
        self.click('#undo-quote')
        self.assertEqual('', self.js("$('compose').value"))
        self.js("$('chat-query').value='结尾';$('chat-query').dispatchEvent(new Event('input'))")
        self.click('#match-question')
        self.assertTrue(self.js("document.querySelectorAll('.chat-user')[1].classList.contains('current-hit')"))
        self.click('#match-return')

    def test_queued_attachment_not_saved_in_history(self):
        self.start_chat("print('READY');input()")
        self.js("""
          const screen_for_file=active_screen, draft=screen_for_file.queue.chat;
          draft.persist=true;
          draft.attachments=[{name:'example.txt',text:'PRIVATE FILE'}];
          screen_for_file.busy=true;
          insert_text('只存这条输入');
          submit_chat();
          screen_for_file.busy=false;
          screen_for_file.control_prompt='';
          screen_for_file.independent=true;
          send_independent=async (_screen,text)=>window.sent_payload=text;
          send_next(screen_for_file);
        """)
        self.wait("!draft.sending")
        self.assertIn('PRIVATE FILE', self.js("window.sent_payload"))
        self.assertEqual(['只存这条输入'], self.js("JSON.parse(localStorage.getItem('link_chat_draft:'+current)).sent"))

    def test_quota_refresh_skips_busy_or_read_only_terminals(self):
        self.start_chat("print('READY');input()")
        self.assertTrue(self.js("typeof refresh_quota === 'function'"))
        self.js("const requests = []; open_model_control = command => requests.push(command)")
        footer = '\n\n  GPT-6.2 Sol medium · ~\\work\n  ? for shortcuts'
        self.show_cli_panel('\x1b[?2004h› /model' + footer + '\x1b[1;9H')
        self.wait("active_screen.control_prompt === '/model'")
        self.js("active_screen.queue.chat.quota_due = 0; refresh_quota()")
        self.show_cli_panel('› Ask Codex to do anything' + footer + ' · esc to interrupt\x1b[1;3H')
        self.wait("active_screen.control_prompt === undefined")
        self.js("refresh_quota()")
        self.show_cli_panel('  Approve action?\n› 1. Yes\n  Enter to confirm · Esc to cancel\n'
                            '› Ask Codex to do anything' + footer + '\x1b[4;3H')
        self.wait("active_screen.menu")
        self.js("refresh_quota(); active_screen.queue.chat.quota_due = Infinity")
        self.show_cli_panel('› Ask Codex to do anything' + footer + '\x1b[1;3H')
        self.wait("!$('model').disabled")
        self.click('#show-terminal')
        self.js("active_screen.queue.chat.quota_due = 0; refresh_quota()")
        self.server.terminals.set_read_only(self.server.terminals.list_terminals()[0]['terminal_id'], True)
        self.wait("!active_screen.writable")
        self.click('#show-chat')
        self.js("refresh_quota()")
        self.assertEqual(self.js('requests'), [])

    def test_codex_model_and_limits_use_the_live_prompt(self):
        self.account_quota.return_value = '5 小时 剩余 73% · 本周 剩余 20%'
        self.start_chat(r"""
import ctypes, msvcrt
kernel = ctypes.windll.kernel32
kernel.SetConsoleMode(kernel.GetStdHandle(-10), 0x0200)
def show(text):
    print('\x1b[?2004h\x1b[2J\x1b[HREADY\n' + text, end='', flush=True)
def prompt(model, notice=''):
    row = 2 + notice.count('\n')
    show(notice + '› Ask Codex to do anything\n\n  ' + model + ' · ~\\work\n  ? for shortcuts\x1b[' + str(row) + ';3H')
def expect(keys):
    for key in keys:
        actual = msvcrt.getwch()
        assert actual == key, (repr(actual), repr(key))
def command(name):
    expect(name)
    show('› ' + name + '\n\n  gpt-5 default ·\n  ~\\work\x1b[2;' + str(len(name)+3) + 'H')
    expect('\r')
prompt('gpt-5 default')
command('/model')
show('Select Model and Effort\n› 1. Model A   First\n  2. Model B   Second\nenter select · esc back')
# ConPTY 将下方向键交给 Windows 控制台，getwch 分两次读出扩展键。
expect('\xe0P')
show('Select Model and Effort\n  1. Model A   First\n› 2. Model B   Second\nenter select · esc back\x1b[4;3H')
expect('\r')
show('Select Reasoning Level for Model B\n› 1. Low (default)   Fast\nenter default · s session · esc back')
expect('s')
# 模型切换完成后，Codex 可能在可编辑的输入框上方展示非阻塞通知。
prompt('Model B low', '  Your 2026 Codex Recap\n\n› Watch now\n  Don’t ask again for 2026\n\n'
       '  ↑↓ choose · enter select · esc dismiss · type to continue\n\n\n')
input()
""")
        self.assertTrue(self.js("!!$('model') && !!$('quota')"))
        self.wait("$('model').innerText.includes('gpt-5') && !$('model').disabled")
        self.js("$('compose').value='draft'; $('compose').dispatchEvent(new Event('input'))")
        self.click('#model')
        self.wait("document.querySelectorAll('#model-options button:enabled').length === 2")
        self.click('#model-options button:nth-child(2)')
        self.wait("$('model-options').innerText.includes('Low') && !$('close-model').disabled")
        self.click('#model-options button')
        self.wait("$('model').innerText.includes('Model B') && !active_screen.controlling")
        self.assertTrue(self.js("!$('compose').disabled && !$('model').disabled"))
        self.assertNotIn('Watch now', self.js("$('transcript').innerText"))
        self.assertIn('READY', self.js("$('transcript').innerText"))
        self.assertIn('Codex Recap', self.js("$('screen').textContent"))
        self.assertEqual(self.js("$('compose').value"), 'draft')
        self.js("$('compose').value=''; $('compose').dispatchEvent(new Event('input'))")
        self.wait("$('quota').innerText.includes('73%') && $('quota').innerText.includes('20%') && $('model-panel').hidden")
        self.assertNotIn('91%', self.js("$('quota').innerText"))
        self.assertFalse(self.js("$('compose').disabled"))
        self.assertEqual(self.texts('.chat-user'), [])
        self.assertIn('73%', self.js("$('quota').innerText"))
        self.page.send('Emulation.setDeviceMetricsOverride', dict(width=390, height=840, deviceScaleFactor=1, mobile=False))
        try:
            self.assertTrue(self.js("['model-name','quota'].every(id=>$(id).scrollWidth <= $(id).clientWidth)"))
            self.assertTrue(self.js("$('send').getBoundingClientRect().right <= window.innerWidth"))
        finally:
            self.page.send('Emulation.clearDeviceMetricsOverride', {})
        self.show_cli_panel('› Ask Codex to do anything\n\n  Model B low ·\n  ~\\project · task\n  ? for shortcuts\x1b[1;3H')
        self.wait("$('transcript').innerText.indexOf('READY') === -1")
        self.assertEqual(self.js("$('model').innerText"), 'Model B')
        self.assertIn('73%', self.js("$('quota').innerText"))

    def test_codex_optional_notice_keeps_controls_but_confirmation_blocks(self):
        self.start_chat("print('READY');input()")
        prompt = '\n\n› Ask Codex to do anything\n\n  GPT-6.2 Sol medium · ~\\work\n  ? for shortcuts'
        self.show_cli_panel('\x1b[?2004h• Done\n  Your 2027 Codex Recap\n\n  Watch now\n› Don’t ask again for 2027\n\n'
                            '  ↑↓ choose · enter select · esc dismiss ·\n  type to continue' + prompt + '\x1b[10;3H')
        self.wait("$('model').innerText.includes('GPT-6.2 Sol')")
        self.assertEqual(self.texts('.chat-user'), [])
        self.assertEqual(self.texts('.chat-agent .message-body'), ['Done'])
        self.assertTrue(self.js("!$('compose').disabled && !$('model').disabled"))
        self.show_cli_panel('  Approve action?\n› 1. Yes\n  2. No\n  Enter to confirm · Esc to cancel' + prompt + '\x1b[6;3H')
        self.wait("$('transcript').innerText.includes('Approve action?')")
        self.assertTrue(self.js("$('compose').disabled && $('model').disabled"))

    def test_codex_controls_recover_an_unsubmitted_command(self):
        # 模拟 Codex 启动、命令补全和返回原输入框，让真实终端验证没有重复键入命令。
        self.start_chat(r"""
import msvcrt
def show(text, cursor):
    print('\x1b[?2004h\x1b[2J\x1b[HREADY\n' + text + '\x1b[' + cursor + 'H', end='', flush=True)
def expect(keys):
    for key in keys:
        actual = msvcrt.getwch()
        assert actual == key, (repr(actual), repr(key))
footer = '\n\n  GPT-6.2 Sol medium · ~\\project'
def pending():
    show('› /model  GPT-6.2 Sol · choose model and reasoning effort\n\n› /model' + footer, '4;9')
show('  >_ OpenAI Codex\n     loading\n────────\n› Ask Codex to do anything\n────────\n  ? for shortcuts', '5;3')
expect('x')
pending()
expect('\r')
show('Select Model and Effort\n› 1. Model A   First\nenter select · esc back', '4;1')
expect('\x1b')
show('› /status' + footer, '2;10')
expect('x')
show('› Ask Codex to do anything' + footer, '2;3')
expect('/model')
show('› /model' + footer, '2;9')
expect('\r')
show('Select Model and Effort\n› 1. Model B   Second\nenter select · esc back', '4;1')
expect('\x1b')
show('› /model custom' + footer, '2;16')
input()
""")
        self.wait("$('transcript').innerText.includes('READY')")
        self.assertTrue(self.js("$('model').disabled"))
        self.js(r"active_screen.term.input('x',true)")
        self.wait("$('model').innerText.includes('GPT-6.2 Sol') && !$('model').disabled")
        self.assertNotIn('/model', self.js("$('transcript').innerText"))
        self.assertNotIn('~\\project', self.js("$('transcript').innerText"))
        self.js("$('compose').value='draft'; $('compose').dispatchEvent(new Event('input'))")
        self.assertTrue(self.js("$('send').disabled"))
        self.click('#model')
        self.wait("!$('model-panel').hidden && !$('close-model').disabled && $('model-options').innerText.includes('Model A')")
        self.click('#close-model')
        self.wait("$('model-panel').hidden && $('model').disabled && active_screen.control_prompt === '/status'")
        self.assertIn('/status', self.js("$('screen').textContent"))
        self.js("active_screen.term.input('x',true)")
        self.wait("!$('model').disabled && active_screen.control_prompt === ''")
        self.click('#model')
        self.wait("$('model-options').innerText.includes('Model B') && !$('close-model').disabled")
        self.click('#close-model')
        self.wait("$('model-panel').hidden && $('model').disabled")
        self.assertEqual(self.js("$('compose').value"), 'draft')
        self.assertIn('/model custom', self.js("$('screen').textContent"))

    def test_reported_busy_blocks_models_but_allows_terminal_approval(self):
        self.start_chat("print('READY');input()", 'claude')
        self.js("active_screen.queue.chat.preview_only = true")
        self.show_cli_panel('\x1b[?2004h────────\n❯\n────────\x1b[2;3H')
        self.wait("!$('model').disabled")
        self.js("apply_record(active_screen, {status:'ready', busy:true})")
        self.assertTrue(self.js("active_screen.busy"))
        self.assertTrue(self.js("$('model').disabled"))
        self.js("open_model_control('/model')")
        self.assertFalse(self.js("!!active_screen.controlling"))
        self.js("apply_record(active_screen, {status:'ready', busy:false})")
        self.assertFalse(self.js("$('model').disabled"))
        # 排队期间才收到忙碌状态，先前点击的模型命令也不能写入。
        self.js("""
          active_screen.queue.writes = new Promise(resolve => window.resume_writes = resolve);
          open_model_control('/model');
          apply_record(active_screen, {status:'ready', busy:true});
          resume_writes();
        """)
        self.wait("active_screen.queue.seq || !active_screen.controlling")
        self.assertEqual(0, self.js("active_screen.queue.seq"))
        # 用户在终端打开了面板。即使屏幕不再重绘，原生记录报空闲时也要解除禁用。
        self.js("apply_record(active_screen, {status:'ready', busy:true})")
        self.show_cli_panel('Select model\n  ❯ 1. Default\n  2. Sonnet\n  enter to save · esc to cancel')
        self.wait("!$('model-panel').hidden")
        self.assertTrue(self.js("$('close-model').disabled"))
        self.js("apply_record(active_screen, {status:'ready', busy:false})")
        self.assertFalse(self.js("active_screen.busy || $('close-model').disabled || $('model-options').querySelector('button').disabled"))
        self.js("apply_record(active_screen, {status:'ready', busy:true})")
        self.assertTrue(self.js("$('model-options').querySelector('button').disabled && $('close-model').disabled"))
        self.js("panel_key(active_screen, '\x1b')")
        self.assertFalse(self.js("!!active_screen.controlling"))
        self.show_cli_panel('Run this command?\n❯ 1. Deny\n  2. Allow\n  Enter to confirm · Esc to cancel')
        self.wait("active_screen.busy && $('request-card').innerText.includes('Deny')")
        self.assertEqual(self.js("active_screen.queue.seq"), 0)
        self.click('#request-card button')
        self.wait("active_screen.queue.seq === 1")

    def test_claude_usage_and_protected_model_picker(self):
        self.start_chat("print('READY');input()", 'claude')
        self.assertTrue(self.js("!!$('model') && !!$('quota')"))
        self.js(r"""active_screen.term.write('\x1b[?2004h\n────────\n❯ pending\n────────\x1b[3;10H', () => render_chat(active_screen))""")
        self.assertTrue(self.js("$('model').disabled"))
        self.show_cli_panel('❯ /model\n  ⎿  Set model to Sonnet for this session only\n────────\n❯\n────────\x1b[4;3H')
        self.wait("$('model').innerText.includes('Sonnet')")
        self.assertEqual(self.texts('.chat-user'), [])
        self.show_cli_panel('Select model\n  ❯ 1. Example\nenter to save · esc to cancel\n────────\n❯\n────────\x1b[5;3H')
        self.wait("$('transcript').innerText.includes('Example')")
        self.assertTrue(self.js("$('model-panel').hidden"))
        self.show_cli_panel('Settings  Status   Config   Usage   Stats\n  Current session\n  Context window: 42% left\n  Estimated cost: $0.0001\n  ←/→ to switch · esc to close')
        self.wait("$('quota').innerText.includes('不可用')")
        self.show_cli_panel('Settings  Status   Config   Usage   Stats\n  Current session\n  ███ 34% used\n  Current week (all models)\n  ██ 8% used\n  ←/→ to switch · esc to close')
        self.wait("$('quota').innerText.includes('66%') && $('quota').innerText.includes('92%')")
        self.assertEqual(self.js("[...$('model-options').querySelectorAll('progress')].map(p=>p.value)"), [66, 92])
        self.show_cli_panel('Select model\n    1. Default    Opus\n  ❯ 2. Sonnet ✔   Fast\n  s to use this session only · enter to save · esc to cancel')
        self.wait("$('model-options').innerText.includes('Sonnet')")
        tid = self.server.terminals.list_terminals()[0]['terminal_id']
        self.server.terminals.set_read_only(tid, True)
        locked_seq = self.server.terminals.info(tid)['seq']
        self.wait("$('model-options').querySelector('button').disabled")
        self.assertTrue(self.js("$('close-model').disabled"))
        self.click('#model-options button')
        self.click('#close-model')
        self.assertEqual(self.server.terminals.info(tid)['seq'], locked_seq)

    def test_wrapped_terminal_draft_blocks_submit(self):
        self.start_chat("print('READY');input()", 'claude')
        self.show_cli_panel('\x1b[?2004h────────────\n❯ 草稿第一行\n  第二行\n────────────\x1b[3;9H')
        self.wait("cli_rows(active_screen)[2].includes('第二行')")
        self.assertEqual(self.js('draft_in_terminal(active_screen)'), '草稿第一行\n第二行')
        self.js("$('compose').value='NEXT'; $('compose').dispatchEvent(new Event('input')); submit_chat()")
        self.assertEqual(self.js('active_screen.queue.seq'), 0)
        self.assertEqual(self.js("$('compose').value"), 'NEXT')
        self.js("active_screen.runtime = 'codex'")
        self.show_cli_panel('› 第一行\n  第二行\n\n  ? for shortcuts\x1b[2;9H')
        self.wait("cli_rows(active_screen)[0].startsWith('›')")
        self.assertEqual(self.js('draft_in_terminal(active_screen)'), '第一行\n第二行')

    def test_paste_confirmation_cannot_submit_after_prompt_change(self):
        self.start_chat("print('READY');input()")
        self.show_cli_panel('\x1b[?2004h› ok\n\n  ? for shortcuts\x1b[1;5H')
        self.wait("cli_rows(active_screen)[0]==='› ok'")
        self.js("""
          const q = active_screen.queue;
          const sent_keys = [];
          send_keys=async (_queue,value)=>{sent_keys.push(value);return true;};
          queue_input(q,'ok',()=>confirm_paste(active_screen,'ok')).then(()=>window.done=true)
        """)
        self.show_cli_panel('Grant access?\n› 1. Allow\n  2. Deny\n  Enter to confirm · Esc to cancel')
        self.wait("!!window.done")
        self.assertEqual(self.js('sent_keys'), ['ok'])

    def test_numbered_prompt_after_quoted_confirmation_is_sendable(self):
        self.start_chat("print('READY');input()")
        self.show_cli_panel('\x1b[?2004h● Example: [y/N]\n› 1. 请检查日志\n\n  ? for shortcuts\x1b[2;15H')
        self.wait("cli_rows(active_screen)[1].includes('请检查日志')")
        self.assertFalse(self.js('!!active_screen.menu'))
        self.js("confirm_paste(active_screen,'1. 请检查日志').then(value=>window.paste_confirmed=value)")
        self.wait('window.paste_confirmed === true', timeout=2)
        self.show_cli_panel('Do you trust this directory?\n› 1. Yes\n  2. No')
        self.wait("cli_rows(active_screen)[1].includes('Yes')")
        self.assertTrue(self.js('!!active_screen.menu'))
        self.assertTrue(self.js("$('compose').disabled"))
        self.assertEqual(self.js("active_screen.queue.seq"),0)

    def show_cli_panel(self, text):
        self.js(r"active_screen.term.write('\x1b[2J\x1b[H'+" + json.dumps(text.replace('\n', '\r\n'))
                + ", () => render_chat(active_screen))")

    def test_dsh_same_model_provider_switch_clears_balance(self):
        self.start_chat("print('READY');input()", 'dsh')
        self.js("""
          const item = state.terminals.find(t => t.terminal_id === current);
          const selection = { provider: 'first', model: 'common' };
          sync_queues([{ ...item, selection }]);
          const chat = active_screen.queue.chat;
          chat.model = 'common';
          chat.quota = '余额 ¥12.36';
          chat.quota_due = Infinity;
          render_models(active_screen);
        """)
        self.assertIn('12.36', self.js("$('quota').innerText"))
        self.js("sync_queues([{ ...item, selection: { ...selection, provider: 'second' } }])")
        self.assertNotIn('12.36', self.js("$('quota').innerText"))
        self.assertTrue(self.js("chat.quota_due == null && chat.model === 'common'"))

    def test_dsh_model_provider_and_balance_are_distinct_from_cost(self):
        self.start_chat("print('READY');input()", 'dsh')
        self.assertTrue(self.js("!!$('model') && !!$('quota')"))
        box = '\n  ╭──────────────────╮\n  ⌸ ❯                ⛶\n  ╰──────────────────╯\n    35/1.0M 0.0%\n    deepseek-flash · max · ≈¥0.50 · ctx 25%'
        self.show_cli_panel('  模型\n  Tab / Shift+Tab 提供商 · ↑/↓ 模型 · Enter 选择 · Esc 取消\n\n'
                            '   最近使用   DeepSeek API\n\n  ❯ DeepSeek Flash ✓\n    DeepSeek Pro\n    Stronger agentic coding…\n\n  推理强度  ←/→ 调整' + box)
        self.wait("document.querySelectorAll('#model-options button').length === 2")
        self.assertIn('提供商', self.js("$('model-panel').innerText"))
        self.assertTrue(self.js("$('compose').disabled"))
        self.show_cli_panel('   DeepSeek 余额 ¥12.36 · 可用' + box)
        self.wait("$('quota').innerText.includes('¥12.36') && $('model').innerText.includes('deepseek-flash')")
        self.assertNotIn('0.50', self.js("$('quota').innerText"))
        self.show_cli_panel('   DeepSeek 余额 · 查询失败' + box)
        self.wait("$('quota').innerText.includes('不可用')")
        self.assertNotIn('12.36', self.js("$('quota').innerText"))
        self.show_cli_panel('  ● Example\n   DeepSeek 余额 ¥88.88 · 可用\n   More text\n   End\n   Answer' + box)
        self.wait("$('transcript').innerText.includes('Answer')")
        self.assertNotIn('88.88', self.js("$('quota').innerText"))

    def test_codex_model_receipts_and_local_shortcut_stay_in_terminal(self):
        self.start_chat("print('READY');input()")
        first = 'Model changed to gpt-6.1-sol low for this session only'
        second = 'Model changed to gpt-6.2-sol high for this session only'
        shortcut = '  Local  ctrl+x b cycle'
        self.show_cli_panel('\x1b[?2004h• ' + first + '\n• ' + second + '\n' + shortcut +
                            '\n› Ask Codex to do anything\n\n  GPT-6.2 Sol high · project\x1b[4;3H')
        self.wait("$('model-name').textContent==='GPT-6.2 Sol'")
        self.assertEqual(self.texts('.chat-agent'), [])
        self.assertEqual(self.texts('.chat-user'), [])
        raw = self.js("cli_rows(active_screen)")
        self.assertIn('• ' + first, raw)
        self.assertIn('• ' + second, raw)
        self.assertIn(shortcut, raw)

        # 用户引用、正文和围栏代码即使包含相同字样也要保留。
        self.show_cli_panel('› ' + first + '\n• Local  ctrl+x b cycle is a shortcut\n'
                            '  ~~~text\n' + second + '\n' + shortcut + '\n  ~~~\n• ' + first + '\n' + shortcut)
        self.wait("$('transcript').textContent.includes('is a shortcut')")
        self.assertEqual(self.texts('.chat-user .message-body'), [first])
        answer = self.js("document.querySelector('.chat-agent .message-body').textContent")
        self.assertIn(second, answer)
        self.assertNotIn(first, answer)
        self.assertEqual(answer.count('ctrl+x b cycle'), 2)

    def test_chat_filters_redrawn_cli_prompt(self):
        self.start_chat(r"""
print('READY')
print('─' * 32 + '\n› Ask Codex to do anything\n' + '─' * 32)
line = input()
print('\x1b[2J\x1b[H› ' + line + '\n• Done\n\n› Ask Codex to do anything\n\n  gpt-5 default · ~\\project')
print('  ← for agents · ? for shortcuts')
input()
""")
        self.js("$('compose').value = 'check'; $('compose').dispatchEvent(new Event('input'))")
        self.click('#send')
        self.wait("$('transcript').innerText.includes('Done')")
        self.assertEqual(self.texts('.chat-user .message-body'), ['check'])
        self.assertEqual(self.texts('.chat-agent .message-body'), ['READY', 'Done'])
        self.click('#show-terminal')
        self.assertIn('Ask Codex', self.js("$('screen').innerText"))

    def test_chat_dsh_leaves_menu_to_terminal(self):
        self.start_chat(r"""
print('READY')
input()
print('   ❯ Setup\n    ←/→ Switch · Enter Confirm · Esc Cancel')
input()
print('\x1b[2J\x1b[H✦ dsh-TUI  v0.21.3\n  ███▀▀▄▄▄ ███▀▀▀▀▀\n  deepseek-flash')
print('  ❯ Question\n  ● Result\n  ╭──────────────────╮\n  ⌸ ❯                ⛶')
print('  ╰──────────────────╯\n    deepseek-flash · max · ctx 0.0%')
input()
""", 'dsh')
        self.js(r"active_screen.term.paste('\r')")
        self.wait("$('transcript').innerText.includes('Setup')")
        self.assertEqual(self.texts('.chat-user'), [])
        self.assertTrue(self.js("$('compose').disabled"))
        self.click('#show-terminal')
        self.js(r"active_screen.term.paste('\r')")
        self.wait("document.querySelector('.xterm-rows').textContent.includes('Result')")
        self.click('#show-chat')
        self.wait("!$('compose').disabled")
        self.assertEqual(self.texts('.chat-user .message-body'), ['Question'])
        self.assertEqual(self.texts('.chat-agent .message-body'), ['Result'])

    def check_multiline(self, runtime, expected):
        # Codex 读取 Windows 按键，另外两种 CLI 读取虚拟终端输入序列。
        self.start_chat(rf"""
import ctypes, msvcrt
codex = {runtime == 'codex'}
if not codex:
    kernel = ctypes.windll.kernel32
    kernel.SetConsoleMode(kernel.GetStdHandle(-10), 0x0200)
print('\x1b[?2004hREADY')
data = ''
while not data.endswith('second'):
    data += msvcrt.getwch()
print('› first\n  second')
if codex:
    input()
print('Received', repr(data))
input()
""", runtime)
        self.js(r"""$('compose').value = 'first\nsecond'; $('compose').dispatchEvent(new Event('input'))""")
        self.click('#send')
        # ConPTY 可能先送达 Received 前缀，等 repr 的结束引号显示后再检查换行按键。
        self.wait(r"""$('transcript').innerText.includes("Received '") && $('transcript').innerText.includes("second'")""")
        self.assertIn(expected, self.js("$('transcript').innerText"))
        self.assertEqual(self.texts('.chat-user .message-body'), ['first\nsecond'])

    def test_chat_bracketed_paste_keeps_line_breaks(self):
        self.check_multiline('claude', r"first\rsecond")

    def test_chat_codex_newline_does_not_submit_first_line(self):
        self.check_multiline('codex', r"first\nsecond")

    def test_chat_dsh_multiline_opens_editor(self):
        self.check_multiline('dsh', r"first\x1b[13;2usecond")

    def test_consultation_history_groups_turns_by_participant(self):
        self.open_project()
        self.js("""
            const test_entry = {caller:'alice', agent_id:'provider', direction:'incoming',
              remote_user:'alice', conversation_id:'shared', cap:'extrinsics', status:'answered'};
            state.consultations = [
              {...test_entry, id:'one', body:'direction?', answer:'forward'},
              {...test_entry, id:'two', body:'units?', answer:'mm'},
              {...test_entry, id:'three', caller:'bob', remote_user:'bob', body:'other'},
              {...test_entry, id:'four', direction:'outgoing', remote_user:'carol', status:'queued', body:'another'}
            ];
            paint_history();
        """)
        self.assertEqual(len(self.texts('#questions details')), 3)
        self.assertIn('已送达', self.texts('#questions summary')[0])
        self.assertIn('bob', self.texts('#questions details')[1])
        self.assertIn('alice', self.texts('#questions details')[2])
        self.assertEqual(self.texts('#questions details:last-child p'), ['direction?', 'forward', 'units?', 'mm'])

    def test_project_with_three_terminals(self):
        self.open_project()
        argv = [sys.executable, '-u', '-c', "print('READY');input()"]
        with patch('link.terminal.launch_argv', return_value=argv):
            for idx, runtime in enumerate(('claude', 'codex', 'dsh'), 1):
                self.click('[data-runtime=' + runtime + ']')
                self.wait(f"document.querySelectorAll('.tab').length === {idx} && !!document.querySelector('.xterm')")
                self.wait("document.querySelector('#foot').textContent.includes('可输入')")
                self.wait("document.querySelector('.xterm-rows').textContent.includes('READY')")
                if idx < 3:
                    self.click('.new')
        before = [t['pid'] for t in self.server.terminals.list_terminals()]
        self.assertEqual(3, len(set(before)))
        self.js('window.before_reload = true')
        self.page.send('Page.reload')
        self.wait("!window.before_reload && document.querySelectorAll('.leaf').length === 3 "
                  "&& document.querySelectorAll('.tab').length === 3 && !!document.querySelector('.xterm')",
                  timeout=30)
        self.click('.leaf.claude')
        self.wait("document.querySelector('.tab.selected.claude') !== null")
        self.click('.selected .close')
        self.assertEqual(before, [t['pid'] for t in self.server.terminals.list_terminals()])
