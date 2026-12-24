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
            if name in ('sessions.js', 'terminal.js', 'chat.js'):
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
        self.wait("$('chat').innerText.includes('Reply 1 HELLO')")
        self.assertEqual(self.texts('.chat-user .message-body'), ['hello'])
        self.assertIn('<b>ok</b>', self.js("$('chat').innerText"))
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
        self.click('.leaf.codex')
        self.wait("$('chat').innerText.includes('READY') && $('compose').disabled && $('send').disabled")
        self.assertEqual(self.js("$('compose').value"), 'private')
        self.click('#send')
        self.assertEqual(self.server.terminals.info(tid)['seq'], 0)
        self.server.terminals.set_read_only(tid, False)
        self.wait("!$('compose').disabled && !$('send').disabled")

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
        self.wait("$('transcript').innerText.includes('Received')")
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
