"""本地命令通过独立的回环凭据访问，不接受用户指定调用者。"""
import contextlib
from datetime import datetime, timezone
import http.client
import io
import json
import os
import threading
from unittest.mock import patch

from link import cli, ui
from link.ported import read_json
from tests.test_desktop_consultation import wait_until
from tests.test_transcript import DesktopFiles, OTHER, SID, lines, response


def invocation(command, uid):
    return lines(dict(response('custom_tool_call', name='exec', input=command, call_id=uid),
                      timestamp=datetime.now(timezone.utc).isoformat()))


class ConsultCliTest(DesktopFiles):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, dict(LINK_DATA=str(self.home), CODEX_THREAD_ID=SID,
                                                     CLAUDE_CODE_SESSION_ID='', DSH_SESSION_ID='')))
        self.enterContext(contextlib.chdir(self.root))

    def invoke(self, *args, code=0):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            rc = cli.main(['consult', *args])
        self.assertEqual(rc, code, output.getvalue())
        return [json.loads(s) for s in output.getvalue().splitlines()]

    def test_wrong_caller(self):
        self.assertEqual(self.invoke('discover', code=1), [{'error': 'offline'}])
        self.codex()
        self.file.write_bytes(lines(self.header))
        server = self.enterContext(ui.make_server(self.home))
        threading.Thread(target=server.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(server.shutdown)
        row, = server.monitor.discover()
        server.monitor.add(row['key'])
        wait_until(lambda: server.monitor.snapshot()[0]['status'] == 'ready')
        qa = server.consultation
        self.enterContext(patch('link.consult_runtime.supported', return_value=True))
        with patch.object(qa, '_run'):
            qa._start()
        qa.connected = True
        qa.handle('qa_bind', dict(key=row['key'], role='private', previous_revision='', connection=''))
        # 仅有相同的环境变量与本机令牌，原端没有对应调用时不得冒用身份。
        self.assertEqual(self.invoke('discover', code=1), [{'error': 'unauthorized'}])
        with self.file.open('ab') as f:
            f.write(invocation('Write-Output "consult discover"', 'unrelated'))
        self.assertEqual(self.invoke('discover', code=1), [{'error': 'unauthorized'}])
        with self.file.open('ab') as f:
            f.write(invocation(r"& 'C:\LA\link\cli.py' consult discover", 'call-a'))
        self.assertEqual(self.invoke('discover'), [{'agents': []}])
        self.assertEqual(self.invoke('discover', code=1), [{'error': 'unauthorized'}])
        with patch.dict(os.environ, CODEX_THREAD_ID=OTHER):
            self.assertEqual(self.invoke('discover', code=1), [{'error': 'unauthorized'}])
        config = read_json(qa.root / 'command.json')
        self.assertNotEqual(config['token'], server.token)
        conn = http.client.HTTPConnection('127.0.0.1', config['port'], timeout=2)
        self.addCleanup(conn.close)
        conn.request('POST', '/api/desktop/qa_state', b'{}', {'Authorization': 'Bearer ' + config['token']})
        self.assertEqual(conn.getresponse().status, 403)
        qa.records['q'] = dict(key=row['key'], id='q', incoming=False, conversation_id='c',
                               status='answered', answer='result', expires_at=9999999999)
        request = dict(op='collect', runtime='codex', sid=SID, home=str(self.home), cwd=self.cwd, id='q',
                       client='a' * 32)
        with self.file.open('ab') as f:
            f.write(invocation('python -m link.cli consult collect q', 'call-b'))
            f.write(lines(response('custom_tool_call_output', call_id='call-b', output='')))
        self.assertEqual(qa.handle('qa_command', request), {'error': 'unauthorized'})
        with self.file.open('ab') as f:
            f.write(invocation('python -m link.cli consult collect different', 'wrong-id'))
        self.assertEqual(qa.handle('qa_command', request | dict(target='')), {'error': 'unauthorized'})
        with self.file.open('ab') as f:
            f.write(invocation('python -m link.cli consult collect q', 'call-c'))
        self.assertEqual(qa.handle('qa_command', request)['answer'], 'result')
        # 模拟本机 HTTP 响应丢失，命令能重取。命令输出完成后才销毁正文。
        with self.file.open('ab') as f:
            f.write(invocation('python -m link.cli consult collect q', 'call-d'))
        self.assertEqual(self.invoke('collect', 'q')[0]['answer'], 'result')
        with self.file.open('ab') as f:
            f.write(invocation('python -m link.cli consult collect q', 'call-e'))
        self.assertEqual(self.invoke('collect', 'q')[0]['status'], 'collected')
        self.assertNotIn('answer', qa.records['q'])
