"""真实回环 Center 和独立工作台。原端用临时项目和合成宿主，不能据此推断原生执行能力。"""
from contextlib import closing, nullcontext
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from queue import Queue
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

from link import collaboration_guard, consult_runtime, desktop_observer, ui
from link.ported import write_json
from tests.test_collaboration_policy import READ, REQUEST, TESTS, WRITE
from tests.test_consult_cli import invocation
from tests.test_consult_live import OPENSSL
from tests.test_desktop_consultation import wait_until
from tests.test_transcript import event, lines, response

HOST = '127.0.0.1'
WITH_TESTS = REQUEST + '，然后运行测试'
HIDDEN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
PROJECT = Path(__file__).resolve().parents[1]
V3 = os.environ.get('LINK_CENTER_DIR')
PYTHON = os.environ.get('LINK_CENTER_PYTHON')
V2 = Path(os.environ.get('LINK_CENTER_V2_DIR', Path(V3 or '.').parent / 'native-center'))

# 插件、命令、轮次校验和受限推理流程都使用正式实现。只有安装元数据、宿主及模型流为合成数据。
DSH_HOST = """
import { randomUUID } from 'node:crypto';
import { createInterface } from 'node:readline';
import { apply } from './link/dsh_plugin/index.js';
const { SID: id, ROOT: cwd } = process.env;
const [read, write] = JSON.parse(process.env.STEPS);
const agent = {
  session: { id, header: { id, cwd }, deriveMessages: () => [] },
  status: 'idle', inbox: { hasPending: false },
  model: { current: () => ({ provider: 'local', model: 'isolated' }) },
  runMaintenance: fn => fn(new AbortController().signal),
};
const boundary = { lastTurn: 1, openTurnStartSeq: null };
let tool;
const ctx = {
  inject: (names, setup) => setup(ctx), effect: setup => setup(),
  agents: { get: sid => sid === id ? agent : undefined, list: () => [agent],
            turnBoundaryOf: () => boundary, currentInitiator: () => agent },
  tools: { register(t) { tool = t; return () => { tool = undefined; }; } },
  llm: { async *stream({ tools, messages, sessionId }) {
    if (tools.length || sessionId !== id) throw new Error();
    const { queries } = JSON.parse(messages.at(-1).content[0].text.split('\\n').at(-1));
    const hz = queries[0]?.result.text;
    const result = !queries.length ? { kind: 'query', query: read }
      : Number(hz) >= 60 ? { kind: 'answer', body: hz + ' Hz' }
      : { kind: 'proposal', operation: write, body: hz + ' Hz' };
    yield { type: 'block-end', block: { type: 'text', text: JSON.stringify(result) } };
    yield { type: 'finish', reason: { kind: 'stop' } };
  } },
};
apply(ctx);
for await (const line of createInterface({ input: process.stdin })) {
  const args = JSON.parse(line), callId = randomUUID();
  boundary.openTurnStartSeq = ++boundary.lastTurn;
  agent.status = 'running';
  try {
    console.log(await tool.execute(args, { name: 'la_collaboration', agent, arguments: args,
      callId, rootCallId: callId, toolStep: true, signal: new AbortController().signal }));
  } finally {
    agent.status = 'idle';
    boundary.openTurnStartSeq = null;
  }
}
"""


class RelayConnection(BaseHTTPRequestHandler):
    """仅在故障试验转发真实回环请求，可以暂扣轮询响应或丢掉发送回包。"""

    def log_message(self, *args):
        pass

    def do_POST(self):
        data = self.rfile.read(int(self.headers['Content-Length']))
        with closing(http.client.HTTPConnection(HOST, self.server.port, timeout=6)) as conn:
            conn.request('POST', self.path, data, dict(self.headers))
            reply = conn.getresponse()
            raw = reply.read()
        if self.server.drop(self.path, data, raw):
            return
        self.send_response(reply.status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class Workstation:
    def __init__(self, case, name):
        self.name = name
        self.home = case.root / name
        self.root = self.home / 'project'
        self.root.mkdir(parents=True)
        self.demo = self.root / 'demo.txt'
        self.server = case.enterContext(ui.make_server(self.home))
        threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True).start()
        case.addCleanup(self.server.shutdown)

    def manage(self, action, **data):
        with closing(http.client.HTTPConnection(*self.server.server_address, timeout=8)) as conn:
            conn.request('POST', '/api/desktop/device_' + action, json.dumps(data).encode(),
                         {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self.server.token})
            reply = conn.getresponse()
            assert reply.status == 200, reply.status
            return json.loads(reply.read())

    def import_agents(self, case, dsh, synthetic):
        self.sid = str(uuid4())
        self.sessions = {'codex': (self.sid, self.demo)}
        self.turn = ''
        self.file = self.home / 'sessions' / f'rollout-2026-01-01T00-00-00-{self.sid}.jsonl'
        self.file.parent.mkdir()
        self.file.write_bytes(lines(dict(type='session_meta', payload=dict(id=self.sid, cwd=str(self.root)))))
        with closing(sqlite3.connect(self.home / 'state_5.sqlite')) as db, db:
            db.execute('CREATE TABLE threads (id, cwd, rollout_path, originator, archived)')
            db.execute('INSERT INTO threads VALUES (?, ?, ?, ?, 0)',
                       (self.sid, str(self.root), str(self.file), 'Codex Desktop'))
        if dsh:
            self.launch_host(case)
        monitor = self.server.monitor
        with patch.dict(os.environ, CODEX_HOME=str(self.home), DSH_HOME=str(self.home)):
            for row in monitor.discover():
                monitor.add(row['key'])
        case.assertCountEqual([r['runtime'] for r in monitor.snapshot()], ['codex', 'dsh'] if dsh else ['codex'])
        wait_until(lambda: all(r['status'] == 'ready' for r in monitor.snapshot()))
        if not synthetic:
            return
        service = self.server.collaboration
        runtime = service.runtime
        inspect_dsh = runtime.inspect_message
        self.calls = {}

        def probe(row):
            if row['runtime'] == 'codex':
                state = runtime.state(row)
                ready = state != 'unavailable'
                return dict(state=state, capabilities=dict(identify=ready, read=ready, execute=ready))
            result = runtime.probe(row)
            if result['capabilities']['identify']:
                result['capabilities'].update(read=True, execute=True)
            return result

        def inspect(row, data):
            result = inspect_dsh(row, data) if row['runtime'] == 'dsh' else self.inspect(data)
            if result.get('query') == READ:
                self.calls.setdefault(data['message_id'], []).append(('read', row['runtime'], row['sid']))
            return result

        # 仅在合成矩阵和故障试验声明读写能力。正式能力回环保留原适配器和探测结果。
        service.link.probe = probe
        runtime.inspect_message = inspect
        runtime.verify_work = self.verify
        runtime.check_condition = self.condition
        runtime.execute = self.execute
        self.refuse = False
        self.submitted, self.writes = [], []
        self.hold = ''
        self.paused, self.resume = threading.Event(), threading.Event()
        case.addCleanup(self.resume.set)

    def launch_host(self, case):
        sid = self.dsh_sid = 'session-' + str(uuid4())
        root = self.home / 'dsh-project'
        root.mkdir()
        self.sessions['dsh'] = sid, root / 'demo.txt'
        folder = desktop_observer._dsh_folder(self.home, root, sid)
        folder.mkdir(parents=True)
        (folder / 'session.v4.jsonl').write_bytes(lines(dict(
            type='session', version=4, cwd=str(root), id=sid, delegationDepth=0)))
        write_json(self.home / 'storages' / 'workspace.json', dict(archivedSessionIds=[]))
        for name in ['dsh', 'dsh-agent', 'dsh-agent-loop', 'dsh-llm', 'dsh-tools']:
            path = self.home if name == 'dsh' else self.home / 'node_modules' / '@deepseek-ai' / name
            write_json(path / 'package.json', dict(name='@deepseek-ai/' + name, version='0.3.0-rc.2'))
        entry = self.home / 'lib' / 'bin.js'
        entry.parent.mkdir()
        entry.touch()
        env = dict(os.environ, SID=sid, ROOT=str(root), DSH_HOME=str(self.home), LINK_DATA=str(self.home),
                   STEPS=json.dumps([READ, WRITE]))
        self.host = subprocess.Popen(
            ['node', '--input-type=module', '-e', DSH_HOST, entry], cwd=PROJECT,
            env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=HIDDEN)
        self.outputs = Queue()

        def collect():
            for line in self.host.stdout:
                self.outputs.put(line)

        reader = threading.Thread(target=collect, daemon=True)
        case.addCleanup(self.host.stdout.close)
        case.addCleanup(self.host.stdin.close)
        case.addCleanup(reader.join, timeout=3)
        case.addCleanup(self.host.wait, timeout=5)
        case.addCleanup(self.host.terminate)
        reader.start()

    def rpc(self, method, **params):
        if params['threadId'] != self.sid:
            raise ValueError()
        if method == 'thread/read':
            return dict(thread=dict(id=self.sid, cwd=str(self.root), path=str(self.file), ephemeral=False,
                                    source='appServer', originator='Codex Desktop',
                                    status=dict(type='active' if self.turn else 'idle')))
        if method == 'thread/turns/list':
            return dict(data=[dict(id=self.turn or 'previous', status='inProgress' if self.turn else 'completed')])
        raise ValueError()

    def command(self, runtime, op, target='', *, body=REQUEST, error=False):
        if runtime == 'dsh':
            args = dict(op=op)
            if op == 'send':
                args.update(pair_id=target, body=body)
            if op == 'result':
                args.update(message_id=target)
            self.host.stdin.write(json.dumps(args).encode() + b'\n')
            self.host.stdin.flush()
            return json.loads(self.outputs.get(timeout=8))
        args = [sys.executable, '-m', 'link.cli', 'consult', op]
        if target:
            args.append(target)
        if op == 'send':
            args.extend(['--body', body])
        self.turn, uid = uuid4().hex, uuid4().hex
        with self.file.open('ab') as stream:
            stream.write(lines(event('task_started', turn_id=self.turn)))
            stream.write(invocation(subprocess.list2cmdline(args), uid))
        env = dict(os.environ, LINK_DATA=str(self.home), CODEX_HOME=str(self.home), CODEX_THREAD_ID=self.sid,
                   DSH_SESSION_ID='', CLAUDE_CODE_SESSION_ID='', PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1',
                   PYTHONPATH=str(PROJECT))
        try:
            proc = subprocess.run(args, capture_output=True, cwd=self.root, env=env, timeout=12, creationflags=HIDDEN)
            assert proc.returncode == int(error), proc.returncode
            return json.loads(proc.stdout)
        finally:
            with self.file.open('ab') as stream:
                stream.write(lines(response('custom_tool_call_output', call_id=uid), event('task_complete')))
            self.turn = ''

    def inspect(self, data):
        if not data.get('queries'):
            return dict(kind='query', query=READ)
        hz = data['queries'][0]['result']['text']
        if int(hz) >= 60:
            return dict(kind='answer', body=hz + ' Hz')
        return dict(kind='proposal', operation=WRITE, body=hz + ' Hz')

    def verify(self, row, data):
        if (data['target']['agent_id'], row['runtime'], row['sid']) != self.selected:
            return []
        if Path(row['root']) != self.sessions[row['runtime']][1].parent:
            return []
        return {REQUEST: [WRITE], WITH_TESTS: [WRITE, TESTS]}.get(data['body'], [])

    def condition(self, row, data, operation):
        if operation not in self.verify(row, data):
            return 'unknown'
        if operation == TESTS:
            return 'proceed'
        result = collaboration_guard.read_local(row, READ)
        if result['state'] != 'ok' or result.get('truncated'):
            return 'unknown'
        return 'satisfied' if int(result['text']) >= 60 else 'proceed'

    def execute(self, row, data, before_tool):
        mid = data['message_id']
        self.calls[mid].append(('submit', row['runtime'], row['sid']))
        self.submitted.append(mid)
        demo = self.sessions[row['runtime']][1]
        identity = dict(task_id=data['task_id'], native_turn=uuid4().hex)
        if self.refuse:
            return dict(identity, state='declined', body='原端拒绝')
        if self.hold == 'tool':
            self.paused.set()
            self.resume.wait(10)
        call = dict(WRITE, **identity, call_id=uuid4().hex)
        if before_tool(mid, call) is True:
            demo.write_text('60', encoding='utf-8')
            self.calls[mid].append(('write', row['runtime'], row['sid']))
            self.writes.append(mid)
        if data['body'] == WITH_TESTS:
            # 合成第二步只核对临时项目的频率，不启动真实测试进程。
            check = dict(TESTS, **identity, call_id=uuid4().hex)
            if before_tool(mid, check) is True and demo.read_text(encoding='utf-8') == '60':
                return dict(identity, state='completed', body='测试通过')
            return dict(identity, state='unknown', body='测试未通过')
        if mid not in self.writes:
            return dict(identity, state='unknown', body='未写入')
        if self.hold == 'result':
            self.paused.set()
            self.resume.wait(10)
            return dict(identity, state='completed', body='迟到的原端结果')
        return dict(identity, state='completed', body='已调到 60 Hz')


@unittest.skipUnless(V3 and PYTHON and os.name == 'nt', '需要独立的 Center、V3 Python 环境及 Windows DPAPI')
class CrossDeviceLiveTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(self.root), DSH_HOME=str(self.root),
                                     ZCODE_HOME=str(self.root), DEEPSEEK_API_KEY='', ZAI_CODING_CN_API_KEY=''))
        self.users = {name: secrets.token_urlsafe(32) for name in ('alice', 'bob', 'carol')}
        self.db = self.root / 'device.db'
        self.logs = self.root / 'logs'
        self.devices = {}

    def relay(self, drop):
        relay = self.enterContext(ThreadingHTTPServer((HOST, 0), RelayConnection))
        relay.port, relay.drop = self.port, drop
        threading.Thread(target=relay.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(relay.shutdown)
        self.url = f'http://{HOST}:{relay.server_port}'

    def start_center(self, *, old=False, port=0, tls=()):
        folder = V2 if old else Path(V3)
        if old or not (folder / 'device_store.py').is_file():
            users = self.root / 'users.json'
            write_json(users, self.users)
            params = ['--users', users]
        else:
            if not self.db.exists():
                # 口令只经管道送进预建账号的子进程，不出现在命令行。
                setup = ('import sys,json,device_store; db=device_store.DeviceStore(sys.argv[1]); '
                         '[db.create_user(k,v) for k,v in json.load(sys.stdin).items()]')
                subprocess.run([PYTHON, '-B', '-c', setup, self.db], cwd=folder, capture_output=True,
                               input=json.dumps(self.users).encode(), check=True, timeout=15, creationflags=HIDDEN)
            params = ['--device-db', self.db]
        proc = self.center = subprocess.Popen(
            [PYTHON, '-B', folder / 'center.py', '--host', HOST, '--port', str(port),
             '--log-dir', self.logs, *params, *tls],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=HIDDEN)
        self.addCleanup(self.stop_center, proc)
        line = proc.stdout.readline().decode()
        self.assertIn('Authenticated relay v2' if old else 'Authenticated relay', line)
        self.port = int(line.rsplit(':', 1)[1])
        self.url = ('https' if tls else 'http') + f'://{HOST}:{self.port}'

    def stop_center(self, proc):
        # 先让工作台和回环转发连接退出，避免终止 Center 时截断仍在途的轮询。
        proc.terminate()
        output, _ = proc.communicate(timeout=5)
        self.assertFalse(output, 'Unexpected Center output after startup')

    def check_storage(self):
        logs = list(self.logs.glob('*.log'))
        self.assertTrue(logs)
        artifacts = b''.join(path.read_bytes() for path in [*logs, *self.db.parent.glob('device.db*')])
        values = [REQUEST, '已调到 60 Hz', '迟到的原端结果', 'demo.txt', str(self.root), *self.users.values()]
        for pc in self.devices.values():
            profile = pc.server.collaboration.link._profile
            values.extend([pc.sid, profile['token'], profile['installation_key']])
            if hasattr(pc, 'dsh_sid'):
                values.append(pc.dsh_sid)
        for value in values:
            self.assertFalse(value.encode() in artifacts or json.dumps(value)[1:-1].encode() in artifacts)
        with closing(sqlite3.connect(self.db.as_uri() + '?mode=ro', uri=True)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM pairs').fetchone(), (0,))
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone(), ('ok',))

    def login(self, pc, account='alice'):
        return pc.manage('login', url=self.url, username=account, password=self.users[account], device_name=pc.name)

    def device(self, name, account='alice', *, dsh=False, synthetic=True):
        if synthetic and not self.devices:
            self.enterContext(patch.object(consult_runtime, '_proxy', lambda home: nullcontext(self.devices[home].rpc)))
        pc = Workstation(self, name)
        self.devices[pc.home] = pc
        pc.import_agents(self, dsh, synthetic)
        result = self.login(pc, account)
        self.assertIn('device_id', result)
        pc.device_id = result['device_id']
        wait_until(lambda: pc.manage('state')['connection']['online'])
        return pc

    def card(self, pc, runtime, peer=None):
        device = (peer or pc).device_id
        return wait_until(lambda: next((c for c in pc.manage('state')['cards'] if c['runtime'] == runtime
                          and c['device_id'] == device and c['capabilities']['read']), None))

    def endpoint(self, pc, runtime, peer=None):
        card = self.card(pc, runtime, peer)
        return {k: card[k] for k in ('device_id', 'agent_id', 'card_revision')}

    def pair(self, a, left, b, right):
        source = self.endpoint(a, left)
        target = self.endpoint(a, right, b)
        result = a.manage('pair', source=source, targets=[target])
        self.assertIn('pairs', result)
        edge, = result['pairs']
        # 用配对时明确选择的两侧会话固定预期，不能根据投递时传进来的会话推导。
        a.selected = source['agent_id'], left, a.sessions[left][0]
        b.selected = target['agent_id'], right, b.sessions[right][0]
        for pc, runtime, remote in [(a, left, right), (b, right, left)]:
            local, = wait_until(lambda: pc.manage('state')['pairs'])
            self.assertEqual(local['revision'], edge['revision'])
            item, = pc.command(runtime, 'pairs')['pairs']
            self.assertEqual(set(item), {'pair_id', 'device', 'name', 'runtime', 'project_label', 'short_id', 'state'})
            self.assertEqual((item['pair_id'], item['runtime']), (edge['pair_id'], remote))
        return dict(pair_id=edge['pair_id'], revision=edge['revision'])

    def isolated(self, other, alice, edge):
        state = other.manage('state')
        self.assertEqual({c['device_id'] for c in state['cards']}, {other.device_id})
        self.assertEqual([d['device_id'] for d in state['devices']], [other.device_id])
        self.assertEqual(other.command('codex', 'pairs'), dict(pairs=[]))
        self.assertEqual(other.command('codex', 'send', edge['pair_id'], error=True), dict(error='unavailable'))
        self.assertEqual(other.manage('pair', source=self.endpoint(other, 'codex'),
                                      targets=[self.endpoint(alice, 'codex')]), dict(error='unavailable'))
        self.assertFalse(other.manage('state')['messages'])

    def disconnect(self, a, b, edge):
        self.assertEqual(a.manage('unpair', **edge), dict(pair_id=edge['pair_id']))
        for pc in (a, b):
            wait_until(lambda: not pc.manage('state')['pairs'])
            history = pc.manage('state')['messages']
            assert history == []
            self.assertFalse(pc.manage('state')['pending'])

    def policy(self, pc, runtime, policy):
        card = self.card(pc, runtime)
        result = pc.manage('policy', key=card['key'], expected=card['card_revision'], policy=policy)
        self.assertIn('card_revision', result)

    def pending(self, pc, mid):
        item, = wait_until(lambda: pc.manage('state')['pending'], timeout=10)
        self.assertEqual((item['message_id'], item['operations'], item['body']), (mid, [WRITE], REQUEST))
        self.assertNotIn(mid, pc.submitted)
        self.assertNotIn(mid, pc.writes)
        return dict(message_id=mid, decision_id=item['decision_id'], allow=True)

    def messages(self, pc, mid):
        return [m for m in pc.manage('state')['messages'] if m['message_id'] == mid]

    def result(self, source, sender, target, mid, expected):
        wait_until(lambda: any(m['kind'] == 'result' for m in self.messages(source, mid)), timeout=10)
        reply = source.command(sender, 'result', mid)
        self.assertEqual(set(reply), {'message_id', 'state', 'body'})
        self.assertEqual((reply['message_id'], reply['state']), (mid, expected), reply)
        result_ids = set()
        for pc in (source, target):
            messages = self.messages(pc, mid)
            # 收发各只记一条原始跨机消息。原端工作投递另按策略和条件核对。
            submissions = sum(m['kind'] == 'message' for m in messages)
            assert submissions == 1
            results = [m for m in messages if m['kind'] == 'result']
            result_ids.update(m['event_id'] for m in results)
            self.assertEqual([(m['state'], m['body']) for m in results], [(expected, reply['body'])])
            self.assertFalse(pc.manage('state')['pending'])
        distinct_results = len(result_ids)
        assert distinct_results == 1
        return reply['body']

    def exchange(self, edge, source, sender, target, receiver, policy):
        self.policy(target, receiver, policy)
        sid, demo = target.sessions[receiver]
        others = [path for name, (_, path) in target.sessions.items() if name != receiver]
        for path in others:
            path.write_text('93', encoding='utf-8')
        for initial in ('60', '30'):
            demo.write_text(initial, encoding='utf-8')
            receipt = source.command(sender, 'send', edge['pair_id'])
            self.assertEqual(set(receipt), {'message_id'})
            mid = receipt['message_id']
            if initial == '30' and policy == 'confirm':
                choice = self.pending(target, mid)
                self.assertEqual(source.manage('decide', **choice), dict(error='stale_decision'))
                self.assertEqual(target.manage('decide', **choice), {})
                self.assertEqual(target.manage('decide', **choice), dict(error='stale_decision'))
            declined = initial == '30' and policy == 'deny'
            body = self.result(source, sender, target, mid, 'declined' if declined else 'completed')
            self.assertIn('30 Hz' if declined else '60 Hz', body)
            expected_writes = int(initial == '30' and policy != 'deny')
            expected_calls = [('read', receiver, sid)]
            if expected_writes:
                expected_calls.extend([('submit', receiver, sid), ('write', receiver, sid)])
            self.assertEqual(target.calls[mid], expected_calls)
            self.assertEqual(target.submitted.count(mid), expected_writes)
            writes = target.writes.count(mid)
            assert writes == expected_writes
            self.assertEqual(demo.read_text(encoding='utf-8'), '30' if declined else '60')
            for path in others:
                self.assertEqual(path.read_text(encoding='utf-8'), '93')
            states = [m['state'] for m in self.messages(source, mid)]
            self.assertEqual(states.count('running'), expected_writes)
            self.assertEqual(states.count('waiting_confirmation'), int(initial == '30' and policy == 'confirm'))

    @unittest.skipUnless((V2 / 'center.py').is_file(), '需要原版 Center V2，可指定 LINK_CENTER_V2_DIR')
    def test_old_center_upgrade_notice(self):
        self.start_center(old=True)
        requests = []

        def observe(path, data, raw):
            requests.append((path, list(json.loads(data))))
            return False

        self.relay(observe)
        pc = Workstation(self, 'first')
        self.assertEqual(self.login(pc), dict(error='unsupported'))
        self.assertFalse(pc.manage('state')['connection']['device_id'])
        self.assertEqual(requests, [('/v3/info', ['v'])])

    def test_production_capabilities(self):
        # 使用生产能力和工作适配器。临时 Codex 目录没有控制套接字，DSH 宿主和模型流为合成数据。
        self.start_center()
        a = self.device('first', dsh=True, synthetic=False)
        b = self.device('second', dsh=True, synthetic=False)
        for pc, peer in [(a, b), (b, a)]:
            dsh = self.card(pc, 'dsh', peer)
            self.assertEqual(dsh['capabilities'], dict(identify=True, read=True, execute=False))
            codex, = [c for c in pc.manage('state')['cards']
                      if c['runtime'] == 'codex' and c['device_id'] == peer.device_id]
            self.assertEqual(codex['state'], 'unavailable')
            self.assertEqual(codex['capabilities'], dict(identify=False, read=False, execute=False))
            target = {k: codex[k] for k in ('device_id', 'agent_id', 'card_revision')}
            self.assertEqual(pc.manage('pair', source=self.endpoint(pc, 'dsh'), targets=[target]),
                             dict(error='unavailable'))
        edge = self.pair(a, 'dsh', b, 'dsh')
        for source, target in [(a, b), (b, a)]:
            self.policy(target, 'dsh', 'allow')
            demo = target.sessions['dsh'][1]
            for hz, state in [('72', 'completed'), ('30', 'unavailable')]:
                demo.write_text(hz, encoding='utf-8')
                mid = source.command('dsh', 'send', edge['pair_id'])['message_id']
                self.assertEqual(self.result(source, 'dsh', target, mid, state), hz + ' Hz')
                self.assertEqual(demo.read_text(encoding='utf-8'), hz)
                self.assertFalse(target.demo.exists())
                self.assertNotIn('running', [m['state'] for m in self.messages(source, mid)])
        for pc in (a, b):
            monitor = pc.server.monitor
            with monitor.lock:
                self.assertEqual(monitor.db.execute('SELECT count(*) FROM device_tasks').fetchone()[0], 0)
        self.disconnect(a, b, edge)

    def test_mixed_message_matrix(self):
        # 合成原端的调度矩阵只验证跨机协作层，不能作为真实原端的工作能力证据。
        self.start_center()
        a, b, other = self.device('first', dsh=True), self.device('second', dsh=True), self.device('third', 'carol')
        for left, right in [('codex', 'codex'), ('codex', 'dsh'), ('dsh', 'dsh')]:
            edge = self.pair(a, left, b, right)
            self.isolated(other, a, edge)
            for source, sender, target, receiver in [(a, left, b, right), (b, right, a, left)]:
                for policy in ['deny', 'confirm', 'allow']:
                    with self.subTest(source=source.name, sender=sender, receiver=receiver, policy=policy):
                        self.exchange(edge, source, sender, target, receiver, policy)
            self.disconnect(a, b, edge)
        self.check_storage()

    def test_revocation_and_late_result(self):
        self.start_center()
        held, release, delivered = threading.Event(), threading.Event(), threading.Event()

        def delay_poll(path, data, raw):
            if path == '/v3/poll' and any(e['kind'] == 'result' for e in json.loads(raw).get('events', [])):
                held.set()
                if release.wait(4):
                    delivered.set()
            return False

        self.relay(delay_poll)
        a, b = self.device('first'), self.device('second')
        edge = self.pair(a, 'codex', b, 'codex')
        self.policy(b, 'codex', 'allow')
        b.demo.write_text('30', encoding='utf-8')
        mid = a.command('codex', 'send', edge['pair_id'])['message_id']
        try:
            self.assertTrue(held.wait(10))
            # 旧轮询已经拿到终态，但还没回到发起端。此时发起端断开，接收端重新配对。
            self.disconnect(a, b, edge)
            new = b.manage('pair', source=self.endpoint(b, 'codex'), targets=[self.endpoint(b, 'codex', a)])
            new_edge, = new['pairs']
            self.assertNotEqual(new_edge['revision'], edge['revision'])
        finally:
            release.set()
        self.assertTrue(delivered.wait(2))
        for pc in (a, b):
            wait_until(lambda: any(p['revision'] == new_edge['revision'] for p in pc.manage('state')['pairs']))
            self.assertEqual(pc.manage('state')['messages'], [])
        self.assertEqual(a.command('codex', 'result', mid, error=True), dict(error='unavailable'))
        self.exchange(new_edge, a, 'codex', b, 'codex', 'allow')
        self.assertEqual((b.submitted.count(mid), b.writes.count(mid)), (1, 1))
        self.disconnect(b, a, dict(pair_id=new_edge['pair_id'], revision=new_edge['revision']))
        self.check_storage()

    def test_lost_receipt_before_work(self):
        self.start_center()
        dropped = threading.Event()

        def drop_receipt(path, data, raw):
            if path != '/v3/send' or json.loads(data)['event']['kind'] != 'received' or dropped.is_set():
                return False
            dropped.set()
            return True

        self.relay(drop_receipt)
        a, b = self.device('first'), self.device('second')
        edge = self.pair(a, 'codex', b, 'codex')
        self.policy(b, 'codex', 'allow')
        b.demo.write_text('30', encoding='utf-8')
        mid = a.command('codex', 'send', edge['pair_id'])['message_id']
        self.assertTrue(dropped.wait(8))
        wait_until(lambda: self.messages(a, mid)[-1]['state'] == 'interrupted', timeout=12)
        self.assertEqual(a.command('codex', 'result', mid)['state'], 'interrupted')
        self.assertEqual(b.demo.read_text(encoding='utf-8'), '30')
        self.exchange(edge, a, 'codex', b, 'codex', 'allow')
        self.assertNotIn(mid, b.submitted)
        self.assertNotIn(mid, b.writes)
        self.disconnect(a, b, edge)

    def test_lost_ack_after_write(self):
        self.start_center()
        held, drop = threading.Event(), threading.Event()

        def lose_reply(path, data, raw):
            if path != '/v3/send' or json.loads(data)['event']['kind'] != 'result' or held.is_set():
                return False
            if not json.loads(raw)['ok']:
                return False
            held.set()
            drop.wait(4)
            return True

        self.relay(lose_reply)
        a, b = self.device('first'), self.device('second')
        edge = self.pair(a, 'codex', b, 'codex')
        self.policy(b, 'codex', 'allow')
        original = b.server.collaboration.link.instance_id
        b.demo.write_text('30', encoding='utf-8')
        mid = a.command('codex', 'send', edge['pair_id'])['message_id']
        try:
            self.assertTrue(held.wait(10))
            wait_until(lambda: any(e['kind'] == 'result' for e in self.messages(a, mid)))
        finally:
            drop.set()
        wait_until(lambda: b.manage('state')['connection']['online']
                   and b.server.collaboration.link.instance_id != original, timeout=12)
        self.card(a, 'codex', b)
        self.assertIn('60 Hz', self.result(a, 'codex', b, mid, 'completed'))
        self.exchange(edge, a, 'codex', b, 'codex', 'allow')
        self.assertEqual((b.submitted.count(mid), b.writes.count(mid)), (1, 1))
        self.disconnect(a, b, edge)

    def test_disconnect_before_and_after_approval(self):
        self.start_center()
        a, b = self.device('first'), self.device('second')
        edge = self.pair(a, 'codex', b, 'codex')
        b.demo.write_text('30', encoding='utf-8')
        for confirmed in (False, True):
            with self.subTest(confirmed=confirmed):
                mid = a.command('codex', 'send', edge['pair_id'])['message_id']
                choice = self.pending(b, mid)
                if confirmed:
                    # 审批期间原会话变忙。工作排队，此时断线应取消尚未提交的工作。
                    b.turn = 'busy'
                    self.assertEqual(b.manage('decide', **choice), {})
                    wait_until(lambda: any(m['state'] == 'queued' for m in self.messages(a, mid)))
                epoch = a.server.collaboration.link.epoch
                self.center.terminate()
                self.center.wait(timeout=5)
                for pc in (a, b):
                    wait_until(lambda: not pc.manage('state')['connection']['online'])
                self.assertEqual(b.manage('decide', **choice), dict(error='stale_decision'))
                b.turn = ''
                self.start_center(port=self.port)
                for pc, other in [(a, b), (b, a)]:
                    self.card(pc, 'codex', other)
                    self.assertNotEqual(pc.server.collaboration.link.epoch, epoch)
                    self.assertEqual(pc.manage('state')['pairs'][0]['revision'], edge['revision'])
                    self.assertFalse(pc.manage('state')['pending'])
                self.assertEqual(a.command('codex', 'result', mid)['state'], 'interrupted')
                self.assertEqual(b.demo.read_text(encoding='utf-8'), '30')
                self.assertEqual(b.submitted, [])
        self.exchange(edge, a, 'codex', b, 'codex', 'confirm')
        self.assertEqual(len(b.writes), 1)
        self.disconnect(a, b, edge)
        self.check_storage()

    def test_changed_condition_and_native_refusal(self):
        self.start_center()
        a, b = self.device('first'), self.device('second')
        edge = self.pair(a, 'codex', b, 'codex')
        for case in ('fixed', 'refuse', 'decline'):
            with self.subTest(case=case):
                b.demo.write_text('30', encoding='utf-8')
                mid = a.command('codex', 'send', edge['pair_id'])['message_id']
                choice = self.pending(b, mid)
                if case == 'fixed':
                    b.demo.write_text('60', encoding='utf-8')
                b.refuse = case == 'refuse'
                self.assertEqual(b.manage('decide', **dict(choice, allow=case != 'decline')), {})
                body = self.result(a, 'codex', b, mid, 'completed' if case == 'fixed' else 'declined')
                self.assertIn(dict(fixed='跳过', refuse='原端拒绝', decline='30 Hz')[case], body)
                self.assertNotIn('running', [e['state'] for e in self.messages(a, mid)])
                self.assertEqual(b.submitted.count(mid), int(case == 'refuse'))
                self.assertFalse(b.writes)
        self.disconnect(a, b, edge)

    def test_revoke_before_tool_or_result(self):
        self.start_center()
        a, b = self.device('first'), self.device('second')
        for phase in ('tool', 'result'):
            with self.subTest(phase=phase):
                edge = self.pair(a, 'codex', b, 'codex')
                self.policy(b, 'codex', 'allow')
                b.demo.write_text('30', encoding='utf-8')
                b.hold = phase
                b.resume.clear()
                b.paused.clear()
                mid = a.command('codex', 'send', edge['pair_id'])['message_id']
                try:
                    self.assertTrue(b.paused.wait(10))
                    self.policy(b, 'codex', 'deny')
                    self.policy(b, 'codex', 'allow')
                finally:
                    b.resume.set()
                wait_until(lambda: not b.server.collaboration.workers)
                self.assertEqual((b.submitted.count(mid), b.writes.count(mid)), (1, int(phase == 'result')))
                if phase == 'tool':
                    self.assertNotIn('running', [e['state'] for e in self.messages(b, mid)])
                for pc in (a, b):
                    self.assertNotIn('迟到的原端结果', str(self.messages(pc, mid)))
                self.disconnect(b, a, edge)

    def test_satisfied_write_preserves_following_test(self):
        self.start_center()
        a, b = self.device('first'), self.device('second')
        edge = self.pair(a, 'codex', b, 'codex')
        b.demo.write_text('30', encoding='utf-8')
        mid = a.command('codex', 'send', edge['pair_id'], body=WITH_TESTS)['message_id']
        item, = wait_until(lambda: b.manage('state')['pending'])
        self.assertEqual(item['operations'], [WRITE, TESTS])
        b.demo.write_text('60', encoding='utf-8')
        self.assertEqual(b.manage('decide', message_id=mid, decision_id=item['decision_id'], allow=True), {})
        self.assertEqual(self.result(a, 'codex', b, mid, 'completed'), '测试通过')
        self.assertEqual((b.submitted, b.writes), ([mid], []))
        self.disconnect(a, b, edge)

    @unittest.skipUnless(OPENSSL, '需要 OpenSSL 生成临时证书')
    def test_https(self):
        cert, key = self.root / 'test.pem', self.root / 'key.pem'
        subprocess.run([OPENSSL, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=localhost', '-addext', 'subjectAltName=IP:127.0.0.1',
                        '-keyout', key, '-out', cert], capture_output=True, check=True, timeout=15)
        self.start_center(tls=['--cert', cert, '--key', key])
        pc = Workstation(self, 'untrusted')
        self.assertEqual(self.login(pc), dict(error='offline'))
        with closing(sqlite3.connect(self.db.as_uri() + '?mode=ro', uri=True)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM devices').fetchone(), (0,))
        self.enterContext(patch.dict(os.environ, SSL_CERT_FILE=str(cert)))
        a, b = self.device('first'), self.device('second')
        edge = self.pair(a, 'codex', b, 'codex')
        self.exchange(edge, a, 'codex', b, 'codex', 'confirm')
        self.disconnect(a, b, edge)
        self.check_storage()
