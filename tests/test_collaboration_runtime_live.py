"""用隔离的 Codex App Server 和回环模型检查原线程边界。"""
import json
import os
import time
import unittest
from unittest.mock import patch

from link import consult_runtime as runtime
from tests import test_consult_runtime_live as live


class MarkerModel(live.LocalModel):
    def do_POST(self):
        if self.path != '/v1/responses':
            self.send_error(404)
            return
        request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.requests.append(request)
        count = len(self.server.requests)
        text = 'blue' if 'PINNED_BLUE' in json.dumps(request['input']) else 'unknown'
        item = dict(type='message', role='assistant', id=f'm{count}',
                    content=[dict(type='output_text', text=text)])
        if count == 3:
            # 未注册的调用只能检查采样响应，不能证明实际工具会被拦截。
            item = dict(type='function_call', id=f'f{count}', call_id=f'c{count}', name='marker', arguments='{}')
        response = dict(id=f'r{count}')
        events = [dict(type='response.created', response=response),
                  dict(type='response.output_item.added', item=item),
                  dict(type='response.output_item.done', item=item),
                  dict(type='response.completed', response=dict(**response, status='completed'))]
        body = ''.join(f'event: {event["type"]}\ndata: {json.dumps(event)}\n\n' for event in events).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(os.name == 'nt' and os.getenv('LINK_CODEX_EXE'), 'No isolated Windows Codex selected')
class CollaborationRuntimeLiveTest(unittest.TestCase):
    def test_native_turn_boundary(self):
        fixture = live.ConsultRuntimeLiveTest()
        self.addCleanup(fixture.doCleanups)
        with patch.object(live, 'LocalModel', MarkerModel):
            fixture.setUp()
        self.enterContext(patch.dict(os.environ, fixture.env, clear=True))
        server = fixture.start()
        root, home = fixture.root, fixture.home
        config = home / 'config.toml'
        before = config.read_bytes()
        with runtime._proxy(home) as rpc:
            thread = rpc('thread/start', cwd=str(root), ephemeral=False)['thread']
            expected_session = thread['id']
            row = dict(runtime='codex', sid=expected_session, root=str(root), home=str(home), archived=False)
            pinned = rpc('turn/start', threadId=expected_session, input=[dict(type='text', text='PINNED_BLUE')])
            for _ in range(100):
                if runtime.state(row) == 'idle':
                    break
                time.sleep(.1)
            self.assertEqual(runtime.state(row), 'idle')
            source = rpc('thread/read', threadId=expected_session)['thread']['id']
            self.assertEqual(source, expected_session)
            options = dict(threadId=source, expectedTurnId=pinned['turn']['id'],
                           allowInProgressTurn=False, disableMcp=True, stream=False)
            answer = rpc('thread/sample', prompt='QUESTION', **options)
            self.assertEqual(answer['sourceTurnId'], pinned['turn']['id'])
            self.assertEqual(answer['text'], 'blue')
            tool_response = rpc('thread/sample', prompt='MARKER', **options)
            self.assertEqual(len(fixture.model.requests), 3)
            self.assertIsNone(tool_response['text'])
            self.assertEqual(tool_response['sourceTurnId'], pinned['turn']['id'])
            # 首次请求属于建档轮次。0.180.0 的两次采样仍向模型声明本地工具。
            for sample in fixture.model.requests[1:]:
                self.assertIn('exec_command', [tool.get('name') for tool in sample.get('tools', [])])
                self.assertEqual(sample.get('tool_choice'), 'auto')
            turns = rpc('thread/turns/list', threadId=source, itemsView='notLoaded')['data']
            self.assertEqual([turn['id'] for turn in turns], [pinned['turn']['id']])
            self.assertEqual(turns[0]['status'], 'completed')
            requirements = rpc('configRequirements/read')['requirements']
            if not requirements or requirements.get('allowedWebSearchModes') not in ([], ['disabled']):
                self.assertFalse(runtime.can_serve(row))
            for request in fixture.model.requests:
                self.assertNotIn('web_search', [tool['type'] for tool in request.get('tools', [])])
        server.kill()
        server.wait(timeout=5)
        fixture.start()
        self.assertEqual(runtime.state(row), 'closed')
        with self.assertRaisesRegex(ValueError, '^closed$'):
            runtime.answer(row, 'QUESTION', False, lambda: True)
        closed_activations = int(runtime.state(row) != 'closed')
        self.assertEqual(closed_activations, 0)
        self.assertEqual(len(fixture.model.requests), 3)
        self.assertEqual(config.read_bytes(), before)
