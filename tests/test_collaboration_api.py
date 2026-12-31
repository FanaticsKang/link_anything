"""在隔离工作台和回环中转上核对管理、命令、插件与在线问答四种身份。"""
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
from pathlib import Path
import secrets
import subprocess
import threading
import time
from unittest.mock import patch

from link import device_pairs, ui
from link.ported import read_json, write_json
from tests import test_device_link
from tests.test_desktop_consultation import wait_until
from tests.test_device_pairs import message, pair
from tests.test_transcript import DesktopFiles, SID, lines, zstd


class CollaborationFixture(DesktopFiles):
    def setUp(self):
        super().setUp()
        self.calls, self.replies, self.events = [], {}, []
        self.local, self.device, self.epoch = 'local', 'desktop', 'epoch'
        self.token = secrets.token_hex(32)
        self.url = test_device_link.DeviceLinkTest.server(self)
        self.paired = True
        self.folder = self.home / 'desktop_observer' / 'collaboration'
        self.enterContext(patch('link.consult_runtime._executable', return_value=None))

    def reply(self, path, data):
        if path == 'pairs/add':
            self.paired = True
            return 200, dict(v=3, ok=True, pairs=[self.edge])
        if path == 'pairs/remove':
            self.paired = False
        code, reply = test_device_link.DeviceLinkTest.reply(self, path, data)
        if path == 'poll' and data['cards']:
            card, = data['cards']
            self.edge = pair(card)
            reply['cards'].append(dict(card, **self.edge['left'], card_revision='peer-rev',
                                       name='Remote', short_id='peer', state='idle'))
            reply.update(pairs=[self.edge] if self.paired else [], events=self.events)
        return code, reply

    def start(self):
        self.server = self.enterContext(ui.make_server(self.home))
        threading.Thread(target=self.server.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(self.server.shutdown)
        row, = self.server.monitor.discover()
        self.key = row['key']
        self.server.monitor.add(self.key)
        wait_until(lambda: self.server.monitor.snapshot()[0]['status'] == 'ready')

    def request(self, action, data=None, token=None, **headers):
        body = data if isinstance(data, bytes) else json.dumps(data or {}).encode()
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        try:
            conn.request('POST', '/api/desktop/' + action, body, {
                'Content-Type': 'application/json', 'Authorization': 'Bearer ' + (token or self.server.token),
                **headers})
            response = conn.getresponse()
            return response.status, json.loads(response.read() or b'{}')
        finally:
            conn.close()

    def manage(self, action, **data):
        status, result = self.request('device_' + action, data)
        self.assertEqual(status, 200)
        return result

    def login(self):
        reply = self.manage('login', url=self.url, username='alice', password='test-only', device_name='PC')
        self.assertEqual(reply['device_id'], self.device)
        wait_until(lambda: self.manage('state')['connection']['online'])
        wait_until(lambda: any(card['device_id'] == self.device for card in self.server.collaboration.link.cards))
        self.command = read_json(self.folder / 'command.json')['token']
        self.plugin = read_json(self.folder / 'plugin.json')['token']


class CollaborationApiTest(CollaborationFixture):
    def setUp(self):
        super().setUp()
        self.dsh()
        self.file.write_bytes(zstd.compress(lines(self.header)))
        write_json(self.home / 'storages' / 'workspace.json', dict(archivedSessionIds=[]))
        for name in ('command', 'plugin'):
            write_json(self.folder / (name + '.json'), dict(port=1, token='old'))
        self.start()
        self.host = dict(version='0.3.0-rc.2', host_id='host', dsh='session-' + SID, root=self.cwd,
                         home=str(self.home))

    def test_command_is_not_management(self):
        self.login()
        decision = dict(message_id='m', decision_id='yes', allow=True)
        command_approval_status, _ = self.request('device_decide', decision, self.command)
        assert command_approval_status == 403
        tokens = [self.command, self.plugin, self.server.token, self.server.consultation.secret]
        for index, route in enumerate(['device_command', 'device_plugin', 'device_state', 'qa_command']):
            for other, token in enumerate(tokens):
                if other != index:
                    self.assertEqual(self.request(route, token=token)[0], 403, route)
        for token in tokens[:2]:
            for route in ['device_decide', 'device_login', 'device_policy', 'remove', 'qa_state']:
                self.assertEqual(self.request(route, decision, token)[0], 403)
        fake = dict(self.host, op='command', command=dict(op='device_decide', **decision),
                    call_id='call', turn_id='host-1-2')
        self.assertTrue(self.request('device_plugin', fake, self.plugin)[1].get('error'))
        state = self.manage('state')
        for secret in tokens + [self.token, 'test-only', str(self.home), 'session-' + SID]:
            self.assertNotIn(secret, json.dumps(state, ensure_ascii=False))

    def test_json_limits_and_exact_fields(self):
        for header, status in [({'Host': 'example.test'}, 403), ({'Origin': 'null'}, 403),
                               ({'Content-Type': 'text/plain'}, 415)]:
            self.assertEqual(self.request('device_state', **header)[0], status)
        self.assertEqual(self.request('device_state', b'{}' + b' ' * 65534)[0], 200)
        self.assertEqual(self.request('device_state', b'{}' + b' ' * 65535)[0], 413)
        self.assertEqual(self.request('qa_state', b'{}' + b' ' * 8191)[0], 413)
        for data in [b'[]', b'{"x":NaN}', b'{"x":1e900}', b'{"x":1,"x":2}', b'{"token":"x"}']:
            self.assertEqual(self.request('device_state', data)[0], 400)
        self.login()
        for route, data in [('device_login', dict(token='x')), ('device_pair', dict(policy='allow')),
                            ('device_unpair', dict(pair_id='p1', revision='rev-p1', allow=True)),
                            ('device_policy', dict(key=self.key, expected='old', policy='allow', agent_id='p'))]:
            self.assertEqual(self.request(route, data)[0], 400)
        self.assertEqual(len(self.manage('state')['pairs']), 1)

    def test_state_management_and_stale_policy(self):
        self.paired = False
        self.login()
        state = self.manage('state')
        self.assertEqual(set(state), {'connection', 'devices', 'cards', 'pairs', 'pending', 'messages'})
        card, = [c for c in state['cards'] if c.get('key') == self.key]
        self.assertFalse(card['capabilities']['execute'])
        selected = dict(source=dict(self.edge['right'], card_revision=card['card_revision']),
                        targets=[dict(self.edge['left'], card_revision='peer-rev')])
        self.assertEqual(self.manage('pair', **selected)['pairs'], [self.edge])
        edge, = wait_until(lambda: self.manage('state')['pairs'])
        self.assertEqual((edge['key'], edge['peer_agent_id']), (self.key, 'agent-p1'))
        change = dict(key=self.key, expected=card['card_revision'], policy='deny')
        revision = self.manage('policy', **change)['card_revision']
        self.assertEqual(self.manage('policy', **change), dict(error='stale_card'))
        local, = [c for c in self.manage('state')['cards'] if c.get('key') == self.key]
        self.assertEqual((local['card_revision'], local['policy']), (revision, 'deny'))
        self.assertEqual(self.manage('unpair', pair_id='p1', revision='rev-p1'), dict(pair_id='p1'))
        self.assertFalse(self.manage('state')['pairs'])
        self.assertEqual(self.manage('remove', device_id='desktop'), dict(device_id='desktop'))
        self.assertEqual(self.manage('state')['connection']['error'], 'device_removed')

    def test_logged_out_is_quiet_and_stale_credentials_die(self):
        state = self.manage('state')
        self.assertFalse(state['connection']['device_id'])
        self.assertFalse(state['connection']['online'])
        self.assertFalse((self.folder / 'command.json').exists())
        self.assertFalse((self.folder / 'plugin.json').exists())
        self.assertEqual(self.calls, [])
        self.login()
        old = self.command, self.plugin
        self.replies['logout'] = 500, dict(v=3, ok=False, error='internal_error')
        self.assertEqual(self.manage('logout'), dict(error='logged_out_locally'))
        self.assertEqual(self.manage('state')['connection']['error'], 'logged_out_locally')
        self.login()
        for route, token in zip(('device_command', 'device_plugin'), old):
            self.assertEqual(self.request(route, token=token)[0], 403)
        self.server.shutdown()
        self.server.server_close()
        for name in ('command', 'plugin'):
            self.assertFalse((self.folder / (name + '.json')).exists())
        with self.assertRaises(ValueError):
            self.server.collaboration.handle('device_state', {})

    def test_logout_pending_blocks_management_until_retry(self):
        self.login()
        with patch('link.device_link.write_json', side_effect=OSError):
            self.assertEqual(self.manage('logout'), dict(error='logout_pending'))
        state = self.manage('state')
        self.assertEqual(state['connection']['error'], 'logout_pending')
        self.assertFalse(state['connection']['online'])
        self.assertFalse(state['pending'])
        self.assertEqual(self.manage('policy', key=self.key, expected='v', policy='allow')['error'], 'logout_pending')
        self.assertEqual(self.request('device_plugin', self.host, self.plugin)[0], 403)
        self.assertEqual(self.manage('logout'), dict(device_id=self.device))
        self.assertFalse(self.manage('state')['connection']['device_id'])

    def test_locked_route_files_cannot_prevent_logout(self):
        self.login()
        original = Path.unlink

        def locked(path, **kwargs):
            if path.name in ('command.json', 'plugin.json'):
                raise PermissionError()
            return original(path, **kwargs)

        with patch.object(Path, 'unlink', locked):
            self.assertEqual(self.manage('logout'), dict(device_id=self.device))
            self.assertEqual(self.request('device_plugin', self.host, self.plugin)[0], 403)
        self.server.shutdown()
        self.server.server_close()
        self.assertFalse((self.folder / 'command.json').exists())

    def test_relogin_drops_authenticated_pull_in_flight(self):
        self.login()
        runtime = self.server.collaboration.runtime
        plugin = runtime.plugin
        started, resume = threading.Event(), threading.Event()

        def delay(*args, **kwargs):
            started.set()
            resume.wait(4)
            return plugin(*args, **kwargs)

        pull = dict(self.host, op='pull', state='idle', turn_id='', call_id='')
        with patch.object(runtime, 'plugin', delay), ThreadPoolExecutor(1) as pool:
            previous = pool.submit(self.request, 'device_plugin', pull, self.plugin)
            try:
                self.assertTrue(started.wait(2))
                self.manage('logout')
                self.login()
            finally:
                resume.set()
            status, result = previous.result()
            self.assertTrue(status == 403 or result.get('error'))
        self.assertNotIn(self.key, runtime.hosts)
        self.assertEqual(self.request('device_plugin', dict(pull, host_id='new'), self.plugin), (200, {}))

    def test_expired_device_token_stops_polling_and_clears_routes(self):
        self.login()
        self.replies['poll'] = 401, dict(v=3, ok=False, error='invalid_credentials')
        wait_until(lambda: self.manage('state')['connection']['error'] == 'invalid_credentials')
        wait_until(lambda: not (self.folder / 'plugin.json').exists())
        count = len(self.calls)
        self.assertEqual(self.request('device_plugin', self.host, self.plugin)[0], 403)
        self.assertFalse(self.manage('state')['messages'])
        self.assertFalse(self.manage('state')['connection']['device_id'])
        self.assertEqual(len(self.calls), count)

    def test_offline_unpair_marks_local_revocation(self):
        self.login()
        self.replies['poll'] = 500, dict(v=3, ok=False, error='internal_error')
        self.replies['pairs/remove'] = self.replies['poll']
        wait_until(lambda: not self.manage('state')['connection']['online'])
        state = self.manage('state')
        self.assertEqual(len(state['pairs']), 1)
        self.assertEqual(state['cards'][0]['state'], 'unavailable')
        selection = dict(pair_id='p1', revision='rev-p1')
        self.assertEqual(self.manage('unpair', **selection), dict(error='offline'))
        self.assertFalse(self.manage('state')['pairs'])
        self.assertEqual(self.manage('state')['connection']['revocations'], [selection])

    def test_closed_then_dsh_inspection_and_history(self):
        self.login()
        notice = threading.Event()
        self.server.collaboration.notify = notice.set
        self.events = [dict(message(self.edge), expires_at=time.time() + 60)]
        self.assertTrue(notice.wait(4))
        self.events = []
        self.assertEqual(self.manage('state')['messages'][-1]['state'], 'waiting_open')
        pull = dict(self.host, op='pull', state='idle', call_id='', turn_id='')
        item = wait_until(lambda: self.request('device_plugin', pull, self.plugin)[1].get('id'))
        finish = dict(self.host, op='finish', id=item, result=dict(kind='answer', body='blue'))
        self.assertEqual(self.request('device_plugin', finish, self.plugin), (200, {}))
        wait_until(lambda: self.manage('state')['messages'][-1]['state'] == 'completed')
        self.assertEqual(self.manage('state')['messages'][-1]['body'], 'blue')
        self.assertEqual(self.manage('unpair', pair_id='p1', revision='rev-p1'), dict(pair_id='p1'))
        self.assertEqual(self.manage('state')['messages'], [])

    def test_dsh_registered_tool_and_disposal(self):
        self.login()
        for name in ['dsh', 'dsh-agent', 'dsh-agent-loop', 'dsh-llm', 'dsh-tools']:
            folder = self.home if name == 'dsh' else self.home / 'node_modules' / '@deepseek-ai' / name
            write_json(folder / 'package.json', dict(name='@deepseek-ai/' + name, version='0.3.0-rc.2'))
        entry = self.home / 'lib' / 'bin.js'
        entry.parent.mkdir()
        entry.touch()
        script = """
            import assert from 'node:assert/strict';
            import { setTimeout as delay } from 'node:timers/promises';
            import { apply } from './link/dsh_plugin/index.js';
            process.argv[1] = process.env.ENTRY;
            const id = process.env.SID;
            const agent = {
              session: { id, header: { id, cwd: process.env.ROOT }, deriveMessages() {} },
              runMaintenance() { assert.fail(); }, status: 'running',
              model: { current: () => ({ provider: 'test', model: 'test' }) },
            };
            let tool, disposed = false;
            const effects = [];
            const ctx = {
              inject: (names, setup) => setup(ctx), effect: setup => effects.push(setup()),
              agents: { list: () => [agent], get: () => agent, currentInitiator: () => agent,
                        turnBoundaryOf: () => ({ lastTurn: 1, openTurnStartSeq: 2 }) },
              llm: { stream() { assert.fail(); } },
              tools: { register(t) { tool = t; return () => { disposed = true; }; } },
            };
            apply(ctx);
            try {
              for (let i = 0; !tool && i < 150; i++) await delay(10);
              assert.equal(tool?.name, 'la_collaboration');
              const args = { op: 'send', pair_id: 'p1', body: 'check' };
              const exec = { agent, name: tool.name, arguments: args, callId: 'call', rootCallId: 'call',
                             toolStep: true, signal: new AbortController().signal };
              assert.ok(JSON.parse(await tool.execute(args, exec)).message_id);
              for (const release of effects.splice(0)) release();
              assert.ok(disposed);
              await assert.rejects(tool.execute(args, exec));
            } finally {
              for (const release of effects) release();
            }
        """
        result = subprocess.run(['node', '--input-type=module', '-'], input=script, text=True,
                                cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=12,
                                env=dict(os.environ, ENTRY=str(entry), SID=self.host['dsh'], ROOT=self.cwd,
                                         LINK_DATA=str(self.home)))
        self.assertEqual(result.returncode, 0, result.stderr)
        wait_until(lambda: not self.server.collaboration.runtime.hosts)
        self.assertEqual([data['event']['body'] for path, data, _ in self.calls if path == 'send'], ['check'])

    def test_live_local_pending_only_and_once(self):
        self.login()
        service = self.server.collaboration
        operation = dict(tool='write_file', target='demo.txt', args={'content': '60'}, effect='write')
        steps = [operation, dict(operation, target='more.txt')]
        service.runtime.state = lambda row: 'idle'
        service.runtime.verify_work = lambda row, event: steps
        service.runtime.inspect_message = lambda row, event: dict(kind='proposal', operation=operation, body='30')
        self.events = [dict(message(self.edge), expires_at=time.time() + 60)]
        item, = wait_until(lambda: self.manage('state')['pending'])
        self.events = []
        self.assertEqual(set(item), {'key', 'pair_id', 'message_id', 'source', 'target', 'body', 'expires_at',
                                     'operations', 'decision_id'})
        self.assertEqual(item['operations'], steps)
        self.assertEqual(item['body'], 'body-m')
        choice = dict(message_id='m', decision_id=item['decision_id'], allow=False)
        self.assertEqual(self.request('device_decide', choice, self.plugin)[0], 403)
        self.assertEqual(self.manage('decide', **dict(choice, allow=1))['error'], 'invalid_decision')
        self.assertEqual(self.manage('decide', **choice), {})
        self.assertEqual(self.manage('decide', **choice), dict(error='stale_decision'))
        self.assertFalse(self.manage('state')['pending'])
        self.assertEqual(self.manage('state')['messages'][-1]['state'], 'declined')

    def test_restart_projects_only_last_unfinished_event(self):
        self.login()
        # 模拟异常关停后的落盘记录，内存任务和待办均已丢失。
        monitor = self.server.monitor
        scope = self.server.collaboration.link.scope
        with monitor.lock, monitor.db as db:
            for mid in ('waiting', 'running', 'completed', 'submitted'):
                root = message(self.edge, mid)
                if mid != 'submitted':
                    root.update(source=self.edge['right'], target=self.edge['left'],
                                source_instance='local', target_instance='remote')
                self.assertTrue(device_pairs.record(db, scope, root))
                reply = dict(root, source=root['target'], target=root['source'], source_instance=root['target_instance'],
                             target_instance=root['source_instance'])
                receipt = dict(reply, kind='received', event_id=device_pairs.receipt_id(root), body='')
                self.assertTrue(device_pairs.record(db, scope, receipt))
                status = 'running' if mid == 'running' else 'waiting_confirmation'
                self.assertTrue(device_pairs.record(db, scope, dict(reply, event_id='s-' + mid, kind='status',
                                                                     state=status, body='30 Hz')))
                if mid == 'completed':
                    self.assertTrue(device_pairs.record(db, scope, dict(reply, event_id='done', kind='result',
                                                                         state='completed', body='60 Hz')))
                if mid == 'submitted':
                    self.assertTrue(device_pairs.reserve(db, scope, root))
                    db.execute("UPDATE device_tasks SET state='submitted' WHERE message_id=?", (mid,))
        self.server.shutdown()
        self.server.server_close()
        self.start()
        wait_until(lambda: self.manage('state')['connection']['online'])
        state = self.manage('state')
        self.assertFalse(state['pending'])
        histories = {}
        for item in state['messages']:
            histories.setdefault(item['message_id'], []).append(item)
        for mid, expected in [('waiting', 'interrupted'), ('running', 'unknown'), ('completed', 'completed'),
                              ('submitted', 'unknown')]:
            with self.subTest(mid=mid):
                latest = histories[mid][-1]
                self.assertEqual(latest['state'], expected)
                self.assertEqual(latest['body'], '60 Hz' if mid == 'completed' else '30 Hz')
                self.assertNotIn('work_state', latest)
                if mid != 'submitted':
                    self.assertEqual(self.server.collaboration.collect(self.key, mid)['state'], expected)
        self.assertEqual(histories['completed'][-2]['state'], 'waiting_confirmation')
