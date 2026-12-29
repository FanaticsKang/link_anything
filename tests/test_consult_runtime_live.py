"""指定 LINK_CODEX_EXE 为 Windows Codex 0.180.0 可执行文件的绝对路径。

以 python -B -m unittest tests.test_consult_runtime_live 运行。先按原端策略测试拒绝，
再仅在临时测试进程模拟受管策略回包。所有模型请求都发给本机回环服务，不修改系统设置。
"""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from link import consult_runtime as runtime


class LocalModel(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != '/v1/responses':
            self.send_error(404)
            return
        document = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        context = json.dumps(document['input'])
        self.server.requests.append(document)
        if len(self.server.requests) == 1:
            self.server.started.set()
            self.server.release.wait(15)
        text = 'blue' if 'PINNED_BLUE' in context and 'QUESTION' in context else 'ok'
        item = dict(type='message', role='assistant', id='a', content=[dict(type='output_text', text=text)])
        if 'TOOL_ONLY' in context:
            item = dict(type='function_call', name='do_nothing', arguments='{}', call_id='c', id='f')
        events = [dict(type='response.created', response=dict(id='r')),
                  dict(type='response.output_item.added', item=item),
                  dict(type='response.output_item.done', item=item),
                  dict(type='response.completed', response=dict(id='r', status='completed'))]
        payload = ''.join(f'event: {event["type"]}\ndata: {json.dumps(event)}\n\n' for event in events).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@unittest.skipUnless(os.name == 'nt' and os.getenv('LINK_CODEX_EXE'), '需要指定 Windows Codex 0.180.0')
class ConsultRuntimeLiveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.cleanup, tmp)
        folder = Path(tmp.name)
        self.home, self.root = folder / 'codex', folder / 'project'
        self.home.mkdir()
        self.root.mkdir()
        self.exe = Path(os.environ['LINK_CODEX_EXE'])
        self.assertTrue(self.exe.is_absolute() and self.exe.is_file())
        self.enterContext(patch.object(runtime, '_executable', return_value=self.exe))
        self.model = self.enterContext(ThreadingHTTPServer(('127.0.0.1', 0), LocalModel))
        self.model.requests = []
        self.model.started, self.model.release = threading.Event(), threading.Event()
        threading.Thread(target=self.model.serve_forever, daemon=True).start()
        self.addCleanup(self.model.shutdown)
        self.addCleanup(self.model.release.set)
        # 隔离凭据、用户目录、项目、套接字与所有模型请求。只有合成测试服务可以启动新轮次。
        self.env = {k: v for k, v in os.environ.items() if k.upper() in (
            'SYSTEMROOT', 'WINDIR', 'PATH', 'PATHEXT', 'COMSPEC', 'SYSTEMDRIVE', 'PROGRAMFILES',
            'PROGRAMDATA', 'PROCESSOR_ARCHITECTURE', 'NUMBER_OF_PROCESSORS')}
        for key in ('USERPROFILE', 'TEMP', 'TMP', 'APPDATA', 'LOCALAPPDATA', 'HOME'):
            self.env[key] = str(folder)
        self.env.update(CODEX_HOME=str(self.home), CODEX_INTERNAL_ORIGINATOR_OVERRIDE='Codex Desktop',
                        HTTP_PROXY='http://127.0.0.1:1', HTTPS_PROXY='http://127.0.0.1:1',
                        NO_PROXY='127.0.0.1,localhost')
        (self.home / 'config.toml').write_text(f'''model = "gpt-5.4"
model_provider = "loopback"
web_search = "disabled"
sandbox_mode = "read-only"
approval_policy = "never"
[analytics]
enabled = false
[model_providers.loopback]
name = "Loopback"
base_url = "http://127.0.0.1:{self.model.server_port}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0
''', encoding='utf-8')

    @staticmethod
    def cleanup(tmp):
        # Windows 在服务退出后可能短暂保留套接字或目录句柄。
        for _ in range(30):
            try:
                tmp.cleanup()
                return
            except PermissionError:
                time.sleep(.1)
        tmp.cleanup()

    def start(self):
        proc = self.enterContext(subprocess.Popen(
            [self.exe, 'app-server', '--listen', 'unix://'], env=self.env, cwd=self.root,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW))
        self.addCleanup(proc.kill)
        for _ in range(60):
            self.assertIsNone(proc.poll())
            try:
                with runtime._proxy(self.home):
                    return proc
            except (ValueError, OSError):
                time.sleep(.1)
        self.fail('App Server 未在隔离目录中启动')

    def test_guarded_sample_and_restore(self):
        server = self.start()
        with runtime._proxy(self.home) as rpc:
            thread = rpc('thread/start', cwd=str(self.root), ephemeral=False)['thread']
            sid = thread['id']
            row = dict(runtime='codex', sid=sid, root=str(self.root), home=str(self.home), archived=False)
            turn = rpc('turn/start', threadId=sid, input=[dict(type='text', text='PINNED_BLUE')])['turn']
            self.assertTrue(self.model.started.wait(10))
            self.assertEqual(runtime.state(row), 'busy')
            self.assertFalse(runtime.archive(row))
            with self.assertRaisesRegex(ValueError, '^busy$'):
                runtime.answer(row, 'QUESTION', False, lambda: True)
            self.model.release.set()
            for _ in range(40):
                if runtime.state(row) == 'idle':
                    break
                time.sleep(.1)
            if not rpc('configRequirements/read')['requirements']:
                self.assertFalse(runtime.can_serve(row))
                with self.assertRaisesRegex(ValueError, '^unavailable$'):
                    runtime.answer(row, 'QUESTION', False, lambda: True)
            self.enterContext(patch.object(runtime, '_proxy', self.policy_proxy))
            self.assertTrue(runtime.can_serve(row))
            with self.assertRaisesRegex(ValueError, '^busy$'):
                rpc('thread/sample', threadId=sid, expectedTurnId='stale', prompt='QUESTION',
                    disableMcp=True, allowInProgressTurn=False)
            self.assertEqual(len(self.model.requests), 1)
            self.assertEqual(runtime.answer(row, 'QUESTION', False, lambda: True), 'blue')
            with self.assertRaisesRegex(ValueError, '^unavailable$'):
                runtime.answer(row, 'TOOL_ONLY', False, lambda: True)
            self.assertEqual(len(self.model.requests), 3)
            turns = rpc('thread/turns/list', threadId=sid, itemsView='notLoaded')['data']
            self.assertEqual([item['id'] for item in turns], [turn['id']])
        server.kill()
        server.wait(timeout=5)
        self.assertEqual(runtime.state(row), 'offline')
        self.start()
        self.assertEqual(runtime.state(row), 'closed')
        self.assertTrue(runtime.can_serve(row))
        with self.assertRaisesRegex(ValueError, '^closed$'):
            runtime.answer(row, 'QUESTION', False, lambda: True)
        self.assertEqual(runtime.state(row), 'closed')
        self.assertEqual(runtime.answer(row, 'QUESTION', True, lambda: True), 'blue')
        self.assertEqual(len(self.model.requests), 4)
        for request in self.model.requests:
            self.assertNotIn('web_search', [tool['type'] for tool in request.get('tools', [])])
        self.assertTrue(runtime.archive(row))
        self.assertTrue((self.home / 'archived_sessions' / Path(thread['path']).name).is_file())

    @contextmanager
    def policy_proxy(self, home, proxy=runtime._proxy):
        self.assertEqual(home, self.home)
        with proxy(home) as rpc:
            def with_policy(method, **params):
                if method == 'configRequirements/read':
                    return dict(requirements=dict(allowedWebSearchModes=[]))
                return rpc(method, **params)

            yield with_policy
