"""跨电脑命令仅能由原会话尚未结束的那次调用发起。"""
import contextlib
import io
import json
import os
from unittest.mock import patch

from link import cli, codex_collaboration, consult_runtime
from tests.test_collaboration_api import CollaborationFixture
from tests.test_consult_cli import invocation
from tests.test_desktop_consultation import wait_until
from tests.test_transcript import OTHER, SID, event, lines, response


class CollaborationCliTest(CollaborationFixture):
    def setUp(self):
        super().setUp()
        self.codex()
        self.file.write_bytes(lines(self.header, event('task_started', turn_id='original')))
        self.enterContext(patch.dict(os.environ, LINK_DATA=str(self.home), CODEX_THREAD_ID=SID,
                                     CLAUDE_CODE_SESSION_ID='', DSH_SESSION_ID=''))
        self.enterContext(contextlib.chdir(self.root))
        self.enterContext(patch.object(consult_runtime, '_proxy', return_value=contextlib.nullcontext(self.rpc)))
        self.start()

    def rpc(self, method, **params):
        if method == 'thread/read':
            return dict(thread=dict(id=SID, cwd=self.cwd, path=str(self.file), ephemeral=False, source='appServer',
                                    originator='Codex Desktop', status=dict(type='active')))
        if method == 'thread/turns/list':
            return dict(data=[dict(id='original', status='inProgress')])
        self.fail(method)

    def append(self, command, uid, *tail):
        with self.file.open('ab') as stream:
            stream.write(invocation('python -m link.cli consult ' + command, uid))
            stream.write(lines(*tail))

    def invoke(self, *args, code=0):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            rc = cli.main(['consult', *args])
        self.assertEqual(rc, code, output.getvalue())
        return json.loads(output.getvalue())

    def test_one_send_and_collect(self):
        self.login()
        self.append('pairs', 'list')
        edge, = self.invoke('pairs')['pairs']
        self.assertEqual(edge['pair_id'], 'p1')
        self.assertNotIn(self.key, json.dumps(edge))
        self.append('send p1 --body -', 'send')
        with patch('sys.stdin', io.StringIO('查频率')):
            receipt = self.invoke('send', 'p1', '--body', '-')
        mid = receipt['message_id']
        self.assertEqual(self.invoke('send', 'p1', '--body', 'changed', code=1)['error'], 'unauthorized')
        posted = [data['event'] for path, data, _ in self.calls if path == 'send']
        send_count = len(posted)
        assert send_count == 1
        self.assertEqual(posted[0]['body'], '查频率')
        reverse = dict(posted[0], source=self.edge['left'], target=self.edge['right'],
                       source_instance='remote', target_instance='local')
        self.events = [dict(reverse, kind='question', event_id='ask', ref=mid, body='单位？')]
        wait_until(lambda: self.manage('state')['messages'][-1]['kind'] == 'question')
        self.append('result ' + mid, 'question')
        self.assertEqual(self.invoke('result', mid)['question_id'], 'ask')
        self.append('respond ask --body Hz', 'respond')
        self.assertEqual(self.invoke('respond', 'ask', '--body', 'Hz')['message_id'], mid)
        self.events = [dict(reverse, kind='result', event_id='end', state='completed', body='30 Hz')]
        wait_until(lambda: self.manage('state')['messages'][-1]['kind'] == 'result')
        self.append('result ' + mid, 'result')
        result = self.invoke('result', mid)
        assert receipt["message_id"] == result["message_id"]
        self.assertEqual((result['state'], result['body']), ('completed', '30 Hz'))
        self.assertEqual([data['event']['kind'] for path, data, _ in self.calls if path == 'send'],
                         ['message', 'supplement'])

    def test_forged_identity_ended_call_and_extra_mode(self):
        self.assertEqual(self.invoke('pairs', code=1), dict(error='offline'))
        self.login()
        self.assertEqual(self.invoke('pairs', code=1), dict(error='unauthorized'))
        self.append('pairs', 'end', response('custom_tool_call_output', call_id='end', output=''))
        self.assertEqual(self.invoke('pairs', code=1), dict(error='unauthorized'))
        self.append('pairs', 'real')
        for change in [dict(CODEX_THREAD_ID=OTHER), dict(DSH_SESSION_ID=SID), dict(CODEX_HOME=self.cwd)]:
            with patch.dict(os.environ, **change):
                self.assertEqual(self.invoke('pairs', code=1), dict(error='unauthorized'))
        self.append('send p1 --body hello', 'new')
        self.assertEqual(self.invoke('send', 'p1', '--body', 'other', code=1)['error'], 'unauthorized')
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.invoke('send', 'p1', '--body', 'hello', '--execute')
        self.assertNotIn('send', [path for path, *_ in self.calls])

    def end_during_check(self, uid, replacement=None):
        original = codex_collaboration.invocation

        def finish(*args):
            active = original(*args)
            if active == ('original', uid):
                with self.file.open('ab') as stream:
                    stream.write(lines(response('function_call_output', call_id=uid, output='')))
                if replacement:
                    self.append(*replacement)
            return active

        return patch.object(codex_collaboration, 'invocation', finish)

    def test_send_requires_same_pending_call_and_arguments(self):
        self.login()
        for uid, replacement in [('ended', None), ('changed', ('send p1 --body other', 'changed')),
                                 ('replaced', ('send p1 --body hi', 'later'))]:
            with self.subTest(uid=uid), self.end_during_check(uid, replacement):
                self.append('send p1 --body hi', uid)
                self.assertEqual(self.invoke('send', 'p1', '--body', 'hi', code=1)['error'], 'unauthorized')
        self.assertNotIn('send', [path for path, *_ in self.calls])
        self.assertEqual(self.manage('state')['messages'], [])

    def test_respond_requires_pending_call_despite_active_turn(self):
        self.login()
        self.append('send p1 --body hi', 'sent')
        mid = self.invoke('send', 'p1', '--body', 'hi')['message_id']
        root, = [data['event'] for path, data, _ in self.calls if path == 'send']
        self.events = [dict(root, source=self.edge['left'], target=self.edge['right'], source_instance='remote',
                            target_instance='local', kind='question', event_id='ask', ref=mid, body='unit?')]
        wait_until(lambda: self.manage('state')['messages'][-1]['kind'] == 'question')
        self.append('respond ask --body Hz', 'answer')
        with self.end_during_check('answer'):
            self.assertEqual(self.invoke('respond', 'ask', '--body', 'Hz', code=1)['error'], 'unauthorized')
        self.assertEqual([data['event']['kind'] for path, data, _ in self.calls if path == 'send'], ['message'])
        self.assertEqual(self.manage('state')['messages'][-1]['kind'], 'question')
