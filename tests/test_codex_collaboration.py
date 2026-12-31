"""隔离原端通道，核实调用身份和未达标能力的拒绝行为。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timezone
import json
from threading import Lock
from time import monotonic, sleep, time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from link import codex_collaboration, consult_runtime
from link.collaboration import CollaborationRuntime
from tests.test_transcript import DesktopFiles, OTHER, SID, event, lines, response


class CodexCollaborationTest(DesktopFiles):
    def setUp(self):
        super().setUp()
        self.codex()
        self.row = dict(key='local', runtime='codex', sid=SID, home=str(self.home), root=self.cwd,
                        project=self.cwd, status='ready', archived=False)
        self.thread = dict(id=SID, cwd=self.cwd, path=str(self.file), ephemeral=False,
                           source='appServer', originator='Codex Desktop', status=dict(type='active'))
        self.turn = dict(id='original', status='inProgress')
        self.calls = []
        self.enterContext(patch.object(consult_runtime, '_proxy', return_value=nullcontext(self.rpc)))
        self.runtime = CollaborationRuntime(SimpleNamespace(rows={'local': self.row}, lock=Lock()), None)
        self.started = event('task_started', turn_id='original')
        self.message = dict(body='说明这句引文「执行部署」的含义。')
        self.command('python -m link.cli consult send pair --body "hello world"')

    def command(self, command, *tail):
        call = response('function_call', call_id='call', name='exec_command', arguments=json.dumps(dict(cmd=command)))
        call.update(timestamp=datetime.now(timezone.utc).isoformat())
        self.file.write_bytes(lines(self.header, self.started, call, *tail))

    def rpc(self, method, **params):
        self.calls.append((method, params))
        if method == 'thread/read':
            return dict(thread=self.thread)
        if method == 'thread/turns/list':
            return dict(data=[self.turn])
        self.fail(method)

    def test_original_thread_and_native_approval(self):
        original_thread = SID
        self.assertTrue(self.runtime.turn_active(self.row, 'original'))
        # 这里只验证执行中的发起线程，没有向原线程发起任何执行任务。
        executed_thread = next(p['threadId'] for op, p in self.calls if op == 'thread/turns/list')
        assert executed_thread == original_thread
        self.assertTrue(all(p['threadId'] == SID for _, p in self.calls))
        self.assertFalse(self.runtime.turn_active(self.row, 'later'))
        self.assertEqual(self.runtime.state(self.row), 'busy')
        self.assertEqual(self.runtime.verify_work(self.row, self.message), [])
        self.assertEqual(self.runtime.execute(self.row, self.message, self.fail), dict(state='unavailable'))
        with self.assertRaisesRegex(ValueError, '^unavailable$'):
            self.runtime.inspect_message(self.row, self.message)
        unrestricted_calls_before_approval = sum(op not in ('thread/read', 'thread/turns/list') for op, _ in self.calls)
        assert unrestricted_calls_before_approval == 0

    def test_unavailable_directory_does_not_start_codex(self):
        for _ in range(3):
            self.assertEqual(self.runtime.probe(self.row), dict(state='unavailable', capabilities=dict(
                identify=False, read=False, execute=False)))
        self.assertFalse(self.calls)

    def test_idle_closed_and_subagent(self):
        self.thread['status'] = dict(type='idle')
        self.assertEqual(self.runtime.state(self.row), 'busy')
        self.assertFalse(self.runtime.turn_active(self.row, 'original'))
        self.turn.update(status='completed')
        self.assertEqual(self.runtime.state(self.row), 'idle')
        with self.assertRaisesRegex(ValueError, '^unavailable$'):
            self.runtime.inspect_message(self.row, self.message)
        self.thread['status'] = dict(type='notLoaded')
        self.assertEqual(self.runtime.state(self.row), 'closed')
        self.assertFalse(self.runtime.turn_active(self.row, 'original'))
        original = self.thread
        for change in (dict(id=OTHER), dict(cwd=str(self.home)), dict(parentThreadId=OTHER)):
            self.thread = dict(original, **change)
            self.assertEqual(self.runtime.state(self.row), 'unavailable')
            self.assertFalse(self.runtime.turn_active(self.row, 'original'))
        self.assertFalse(any(op in ('thread/resume', 'thread/sample', 'turn/start') for op, _ in self.calls))

    def test_pending_command_bound_to_current_turn(self):
        # L8 扩展旧调用白名单。这里替换其返回值，单独验证原任务中确有该调用。
        self.enterContext(patch.object(consult_runtime, 'invocation', return_value='call'))

        def invoke():
            return codex_collaboration.invocation(self.row, 'send', 'pair', 'hello world')

        self.assertEqual(invoke(), ('original', 'call'))
        command = 'python -m link.cli consult send pair --body "hello world"'
        for invalid in (f'Write-Output \'{command}\'', 'echo ' + command, command + '; echo ok',
                        command.replace('pair', 'other'), command.replace('hello', 'other')):
            self.command(invalid)
            self.assertIsNone(invoke())
        for tail in (response('function_call_output', call_id='call'), event('turn_aborted'),
                     event('task_started', turn_id='later')):
            self.command(command, tail)
            self.assertIsNone(invoke())
        self.command(command)
        self.turn.update(id='later')
        self.assertIsNone(invoke())
        self.turn.update(id='original', status='completed')
        self.assertIsNone(invoke())


class DshRuntimeTest(DesktopFiles):
    def setUp(self):
        super().setUp()
        self.row = dict(key='local', runtime='dsh', sid=SID, home=str(self.home), root=self.cwd,
                        project=self.cwd, status='ready', archived=False)
        self.monitor = SimpleNamespace(rows={'local': self.row}, lock=Lock())
        self.link = SimpleNamespace(check=lambda event: True)
        self.runtime = CollaborationRuntime(self.monitor, self.link)
        self.host = dict(version='0.3.0-rc.2', host_id='host', dsh=SID, root=self.cwd, home=str(self.home))
        self.request = dict(message_id='remote', body='问', expires_at=time() + 10, turn_id='not-native',
                            clarifications=[dict(question='单位？', supplement='Hz')], queries=[])
        self.sent = []

    def post(self, op='pull', **data):
        def command(key, turn_id, request):
            self.sent.append((key, turn_id, request))
            return dict(message_id='outgoing')
        return self.runtime.plugin({**self.host, 'op': op, **data}, command)

    def pull(self, **data):
        return self.post(**dict(dict(state='idle', turn_id='', call_id=''), **data))

    def job(self):
        self.assertFalse(self.pull().get('id'))
        worker = self.enterContext(ThreadPoolExecutor(max_workers=1))
        result = worker.submit(self.runtime.inspect_message, self.row, self.request)
        deadline = monotonic() + 2
        while monotonic() < deadline:
            item = self.pull()
            if item.get('id'):
                return result, item
            sleep(.01)
        self.fail('Missing inspection request')

    def test_project_io_outside_monitor_lock(self):
        def verify(row):
            self.assertFalse(self.monitor.lock.locked())
            return True

        with patch('link.collaboration._project_ok', verify):
            self.assertEqual(self.runtime.state(self.row), 'closed')
            self.pull()
            self.assertFalse(self.runtime.turn_active(self.row, 'other'))
            future, item = self.job()
            self.post('finish', id=item['id'], result=dict(kind='answer', body='已收'))
            self.assertEqual(future.result(2)['kind'], 'answer')

    def test_plugin_receives_local_deadline_only(self):
        self.link.server_offset = -900
        self.link.clock_margin = .5
        local = self.request['expires_at']
        self.request['expires_at'] = local - 900
        future, job = self.job()
        self.assertEqual(job['expires_at'], local - .5)
        self.assertEqual(self.request['expires_at'], local - 900)
        self.post('finish', id=job['id'], result=dict(kind='answer', body='已收'))
        self.assertEqual(future.result(2)['kind'], 'answer')

    def test_only_current_plugin_can_inspect_and_return_once(self):
        self.assertEqual(self.runtime.state(self.row), 'closed')
        for change in (dict(version='0.4.0'), dict(root=str(self.home)), dict(home=self.cwd), dict(dsh=OTHER)):
            with self.assertRaises(ValueError):
                self.pull(**change)
        future, job = self.job()
        self.assertEqual(self.runtime.probe(self.row), dict(state='idle', capabilities=dict(
            identify=True, read=True, execute=False)))
        self.assertEqual(set(job), {'id', 'body', 'expires_at', 'clarifications', 'queries'})
        self.assertEqual(job['clarifications'], self.request['clarifications'])
        self.assertNotIn('id', self.pull())
        result = dict(kind='answer', body='30 Hz')
        for change in (dict(host_id='other'), dict(id='remote'), dict(dsh=OTHER)):
            with self.assertRaises(ValueError):
                self.post('finish', **dict(dict(id=job['id'], result=result), **change))
        self.post('finish', id=job['id'], result=result)
        self.assertEqual(future.result(1), result)
        with self.assertRaises(ValueError):
            self.post('finish', id=job['id'], result=result)
        self.assertEqual(self.runtime.verify_work(self.row, self.request), [])
        self.assertEqual(self.runtime.execute(self.row, self.request, self.fail), dict(state='unavailable'))

    def test_detach_or_changed_identity_drops_waiting_inspection(self):
        future, job = self.job()
        self.post('detach')
        self.assertEqual(self.runtime.state(self.row), 'closed')
        with self.assertRaisesRegex(ValueError, '^unavailable$'):
            future.result(1)
        with self.assertRaises(ValueError):
            self.post('finish', id=job['id'], result=dict(kind='answer', body='late'))
        self.host['host_id'] = 'new-host'
        self.pull()
        self.row['project'] = str(self.home)
        self.assertEqual(self.runtime.state(self.row), 'unavailable')
        with self.assertRaises(ValueError):
            self.pull()

    def test_late_pull_cannot_restore_detached_host(self):
        self.pull()
        self.post('detach')
        with self.assertRaisesRegex(ValueError, '^unavailable$'):
            self.pull()
        self.assertEqual(self.runtime.probe(self.row), dict(state='closed', capabilities=dict(
            identify=False, read=False, execute=False)))
        self.pull(host_id='replacement')
        self.post('detach')
        self.assertEqual(self.runtime.state(self.row), 'idle')
        self.post('detach', host_id='replacement')
        with self.assertRaises(ValueError):
            self.pull(state='busy', turn_id='host-1-5', call_id='call')
        self.assertFalse(self.runtime.turn_active(self.row, 'host-1-5'))

    def test_detach_before_first_pull(self):
        self.post('detach')
        with self.assertRaisesRegex(ValueError, '^unavailable$'):
            self.pull()
        self.assertEqual(self.runtime.state(self.row), 'closed')
        self.pull(host_id='new-host')
        self.assertTrue(self.runtime.probe(self.row)['capabilities']['read'])

    def test_check_before_pull_and_after_finish_outside_lock(self):
        for limit in (1, 2):
            attempts = []

            def check(event):
                self.assertFalse(self.monitor.lock.locked())
                attempts.append(event['message_id'])
                return len(attempts) < limit

            self.link.check = check
            self.pull()
            worker = self.enterContext(ThreadPoolExecutor(max_workers=1))
            future = worker.submit(self.runtime.inspect_message, self.row, self.request)
            deadline = monotonic() + 1
            while monotonic() < deadline and not future.done():
                item = self.pull()
                if item.get('id'):
                    self.assertEqual(limit, 2)
                    self.post('finish', id=item['id'], result=dict(kind='answer', body='late'))
                sleep(.01)
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                future.result(1)
            self.assertEqual(attempts, ['remote'] * limit)

    def test_untrusted_result_fails_closed(self):
        for invalid in (dict(kind='answer', body='ok', allow=True), dict(kind='question', body=''),
                        dict(kind='query', query='not an operation'), dict(kind='proposal', body='change')):
            future, job = self.job()
            self.post('finish', id=job['id'], result=invalid)
            with self.assertRaisesRegex(ValueError, '^unavailable$'):
                future.result(1)

    def test_unload_during_final_check(self):
        future, job = self.job()

        def unload(event):
            self.post('detach')
            return True

        self.link.check = unload
        self.post('finish', id=job['id'], result=dict(kind='answer', body='late'))
        with self.assertRaisesRegex(ValueError, 'unavailable'):
            future.result(1)

    def test_tool_answer_or_new_native_turn_stops_pending_job(self):
        future, job = self.job()
        self.pull(state='busy', turn_id='host-1-6')
        with self.assertRaisesRegex(ValueError, '^unavailable$'):
            future.result(1)
        with self.assertRaises(ValueError):
            self.post('finish', id=job['id'], result=dict(kind='answer', body='late'))

    def test_command_once_only_in_registered_original_turn(self):
        args = dict(op='send', pair_id='pair', body='正文')
        command = dict(turn_id='host-1-5', call_id='call', command=args)
        with self.assertRaises(ValueError):
            self.post('command', **command)
        self.pull(state='busy', turn_id='host-1-5', call_id='call')
        self.assertTrue(self.runtime.turn_active(self.row, 'host-1-5'))
        for change in (dict(turn_id='other'), dict(call_id='other'), dict(command=dict(op='device_decide')),
                       dict(command=dict(args, allow=True))):
            with self.assertRaises(ValueError):
                self.post('command', **dict(command, **change))
        self.assertEqual(self.post('command', **command), dict(message_id='outgoing'))
        with self.assertRaises(ValueError):
            self.post('command', **command)
        self.pull()
        self.assertFalse(self.runtime.turn_active(self.row, 'host-1-5'))
        self.assertEqual(self.sent, [('local', 'host-1-5', args)])


class CollaborationBoundaryTest(unittest.TestCase):
    def test_query_and_proposal_without_execution(self):
        from tests.test_collaboration import CollaborationTest
        pair = CollaborationTest()
        self.addCleanup(pair.doCleanups)
        pair.setUp()
        runtime = pair.right.runtime = CollaborationRuntime(pair.monitor, pair.second)
        row = pair.monitor.rows[pair.x]
        host = dict(version='0.3.0-rc.2', host_id='host', dsh=row['sid'], root=row['root'], home=row['home'])
        path = pair.root / 'demo.txt'
        path.write_text('30 Hz', encoding='utf-8')

        def pull():
            return runtime.plugin(dict(host, op='pull', state='idle', turn_id='', call_id=''), self.fail)

        def respond(result):
            items = []

            def ready():
                item = pull()
                if item:
                    items.append(item)
                return bool(items)

            pair.until(ready)
            runtime.plugin(dict(host, op='finish', id=items[0]['id'], result=result), self.fail)
            return items[0]

        pull()
        mid = pair.left.send(pair.a, 'ax', '查询采集频率，解释引文「设置为 60 Hz」。', 'original')
        respond(dict(error='busy'))
        pair.until(lambda: pair.state(mid) == 'queued')
        respond(dict(kind='query', query=dict(tool='read_file', target='demo.txt', args={}, effect='read')))
        proposal = dict(tool='write_file', target='demo.txt', args=dict(content='60 Hz'), effect='write')
        item = respond(dict(kind='proposal', body='30 Hz，未修改', operation=proposal))
        self.assertEqual(item['queries'][0]['result'], dict(state='ok', text='30 Hz'))
        pair.until(lambda: pair.state(mid) == 'unavailable')
        self.assertEqual(pair.left.collect(pair.a, mid)['body'], '30 Hz，未修改')
        self.assertEqual(path.read_text(encoding='utf-8'), '30 Hz')
        self.assertFalse(any(e.get('state') in ('waiting_confirmation', 'running') for e in pair.sent))
