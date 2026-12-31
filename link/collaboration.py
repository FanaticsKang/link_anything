"""跨设备协作。监控锁保护会话、配对、活动消息和本机历史，原端与网络调用均在锁外。"""
from copy import deepcopy
import json
import secrets
import sqlite3
from threading import Condition, Event, Thread
from time import monotonic, time
from uuid import uuid4

from link import codex_collaboration, collaboration_guard, device_pairs
from link.device_pairs import project_ok as _project_ok
from link.ported import valid_key, write_json
from link.transcript_decoder import native_path

RUNNING = '已开始的操作可能继续，请在原应用中管理。'
UNKNOWN = '结果未知，请在原应用中核实。' + RUNNING
SATISFIED = '已重新核实，条件已满足，跳过执行。'
ACTIVE_WORK = ('submitted', 'running')
LIFETIME = 600
QUEUE_LIMIT = 5
TURN_ENDED = '原轮次已结束，无法补充资料。'
IDENTIFIERS = {'event_id', 'message_id', 'pair_id', 'revision', 'source_instance', 'target_instance', 'turn_id'}
FIELDS = IDENTIFIERS | {'kind', 'source', 'target', 'expires_at', 'body'}
EXTRA = {'message': set(), 'received': set(), 'question': {'ref'}, 'supplement': {'ref'},
         'status': {'state'}, 'result': {'state'}}
STATES = {'status': ('queued', 'waiting_open', 'waiting_confirmation', 'running'),
          'result': ('completed', 'declined', 'busy', 'expired', 'unavailable', 'unknown')}
WORK_NAMES = {'write_file': '文件写入', 'run_script': '脚本运行', 'run_tests': '测试', 'ssh': 'SSH 命令',
              'deploy': '部署'}


def _body(text, required=True):
    if not isinstance(text, str) or (required and not text.strip()):
        raise ValueError('invalid_body')
    try:
        if len(text.encode()) > 8192:
            raise ValueError('body_too_large')
    except UnicodeEncodeError:
        raise ValueError('invalid_body') from None
    return text


def _valid(event, now):
    if not isinstance(event, dict) or not isinstance(event.get('kind'), str):
        return False
    kind = event['kind']
    if kind not in EXTRA or event.keys() != FIELDS | EXTRA[kind]:
        return False
    if (not all(valid_key(event[k]) for k in IDENTIFIERS)
            or (kind == 'message') != (event['message_id'] == event['event_id'])
            or ('ref' in event and not valid_key(event['ref']))
            or (kind in STATES and event['state'] not in STATES[kind])):
        return False
    deadline = event['expires_at']
    if type(deadline) not in (float, int) or not 0 < deadline <= now + LIFETIME:
        return False
    try:
        _body(event['body'], kind in ('message', 'question', 'supplement'))
    except ValueError:
        return False
    return True


def _offset(link, incoming):
    # 旧回环替身没有时差。协议时间原样保留，只将本机等待和展示换算到本机时钟。
    return getattr(link, 'server_offset', 0) + (getattr(link, 'clock_margin', 0) if incoming else 0)


def _identity(row):
    return tuple(row[key] for key in ('key', 'runtime', 'home', 'sid', 'root', 'project'))


def _check_invocation(row, turn_id, call_id, op, target, body=None):
    # Codex 同一轮内可结束一次调用并开始另一条相同命令。只接受最初核实的调用和参数。
    if call_id is not None and codex_collaboration.invocation(row, op, target, body) != (turn_id, call_id):
        raise ValueError('unauthorized')


def _work_scope(rec, row, operation, operations):
    if not isinstance(operations, list) or not operations:
        raise ValueError('unavailable')
    steps = tuple(collaboration_guard.work_key(row, op) for op in operations)
    if collaboration_guard.work_key(row, operation) not in steps:
        raise ValueError('unavailable')
    return rec['scope'], rec['generation'], json.dumps(rec['event'], sort_keys=True), _identity(row), steps


def _reply(root, kind, body='', **fields):
    # 重送原消息只补同号回执。同号异文、轮次或期限变化不匹配已有回执。
    uid = device_pairs.receipt_id(root) if kind == 'received' else uuid4().hex
    event = dict(root, event_id=uid, kind=kind, body=body, **fields)
    if kind != 'supplement':
        event.update(source=root['target'], target=root['source'],
                     source_instance=root['target_instance'], target_instance=root['source_instance'])
    return event


DSH_VERSION = '0.3.0-rc.2'
PLUGIN_FIELDS = {'op', 'dsh', 'home', 'root', 'host_id', 'version'}
PLUGIN_ACTIONS = {'pull': {'state', 'turn_id', 'call_id'}, 'finish': {'id', 'result'}, 'detach': set(),
                  'command': {'turn_id', 'call_id', 'command'}}
COMMAND_FIELDS = {'pairs': set(), 'send': {'pair_id', 'body'}, 'respond': {'question_id', 'body'},
                  'result': {'message_id'}}
MANAGEMENT = {
    'device_state': set(), 'device_login': {'url', 'username', 'password', 'device_name'},
    'device_logout': set(), 'device_remove': {'device_id'}, 'device_pair': {'source', 'targets'},
    'device_unpair': {'pair_id', 'revision'}, 'device_policy': {'key', 'expected', 'policy'},
    'device_decide': {'message_id', 'decision_id', 'allow'},
}
REQUESTS = {'device_logout': 'logout', 'device_remove': 'devices/remove',
            'device_pair': 'pairs/add', 'device_unpair': 'pairs/remove'}
AGENT_FILES = {'device_command': 'command.json', 'device_plugin': 'plugin.json'}


class CollaborationRuntime:
    """原端边界。DSH 的对象、调用和推理请求只在本机内存中短暂关联。"""
    def __init__(self, monitor, link):
        self.monitor = monitor
        self.link = link
        self.hosts = {}
        self.detached_hosts = set()

    def _host(self, row):
        host = self.hosts.get(row['key'])
        if not host:
            return None
        if host['until'] <= monotonic() or host['identity'] != _identity(row):
            self._detach(row['key'])
            return None
        return host

    def _detach(self, key):
        host = self.hosts.pop(key, None)
        if host and host.get('job'):
            host['job']['done'].set()

    def _ready(self, row):
        # 只在锁内复核当前绑定。项目文件核验须在进入锁前完成。
        current = self.monitor.rows.get(row['key'])
        return (current and current['status'] == row['status'] == 'ready'
                and current['archived'] is row['archived'] is False and _identity(current) == _identity(row))

    def state(self, row: dict) -> str:
        if not _project_ok(row):
            return 'unavailable'
        with self.monitor.lock:
            if not self._ready(row):
                return 'unavailable'
            if row['runtime'] == 'dsh':
                host = self._host(row)
                return host['state'] if host else 'closed'
        return codex_collaboration.state(row) if row['runtime'] == 'codex' else 'unavailable'

    def probe(self, row: dict) -> dict:
        # Codex 未开放受限读取，目录刷新无需逐个启动代理。
        state = self.state(row) if row['runtime'] == 'dsh' else 'unavailable'
        identify = state in ('idle', 'busy')
        return dict(state=state, capabilities=dict(identify=identify, read=identify, execute=False))

    def turn_active(self, row: dict, turn_id: str) -> bool:
        if not valid_key(turn_id) or not _project_ok(row):
            return False
        with self.monitor.lock:
            if not self._ready(row):
                return False
            if row['runtime'] == 'dsh':
                host = self._host(row)
                return bool(host and host['state'] == 'busy' and host['turn_id'] == turn_id)
        return row['runtime'] == 'codex' and codex_collaboration.turn_active(row, turn_id)

    def _pull(self, row, host, data):
        state, turn_id, call = data['state'], data['turn_id'], data['call_id']
        if (state not in ('idle', 'busy') or (turn_id != '' and (
                not valid_key(turn_id) or not turn_id.startswith(data['host_id'] + '-') or state != 'busy'))
                or (call != '' and (not turn_id or not valid_key(call)))):
            raise ValueError('unavailable')
        if not host:
            host = self.hosts[row['key']] = dict(identity=_identity(row), host_id=data['host_id'], calls=set())
        if host.get('turn_id') != turn_id:
            host['calls'].clear()
            host.pop('pending_call', None)
        host.update(state=state, turn_id=turn_id, until=monotonic() + 5)
        if call and call not in host['calls']:
            host['pending_call'] = call
        job = host.get('job')
        if job and state != 'idle':
            if not job['sent']:
                job['result'] = dict(error='busy')
            job['done'].set()
        if not job or job['sent'] or job['done'].is_set() or job['item']['expires_at'] <= time():
            return None
        job['sent'] = True
        return job

    def _issue(self, row, host, job):
        # 等插件轮询期间可能已撤销配对。网络核验不能占用监控锁。
        if not job:
            return {}
        if self.link.check(job['event']) is True and _project_ok(row):
            with self.monitor.lock:
                if (self._ready(row) and self._host(row) is host and host.get('job') is job
                        and not job['done'].is_set() and host['state'] == 'idle'
                        and time() < job['item']['expires_at']):
                    return job['item']
        job['done'].set()
        return {}

    def plugin(self, data: dict, command, *, generation=None) -> dict:
        """只供已验专用凭据的本机插件调用。凭据、对象和原轮次不传给 Center。"""
        op = data.get('op')
        if (not isinstance(op, str) or op not in PLUGIN_ACTIONS or data.keys() != PLUGIN_FIELDS | PLUGIN_ACTIONS[op]
                or data['version'] != DSH_VERSION or not valid_key(data['host_id'])):
            raise ValueError('unavailable')
        with self.monitor.lock:
            if generation is not None and generation != self.link.generation:
                raise ValueError('stale_connection')
            matches = [r for r in self.monitor.rows.values() if r['runtime'] == 'dsh' and r['sid'] == data['dsh']
                       and r['root'] == data['root'] and isinstance(data['home'], str)
                       and native_path(r['home']) == native_path(data['home'])]
            if len(matches) != 1:
                raise ValueError('unavailable')
            row = dict(matches[0])
            host = self._host(row)
            binding = (row['home'], row['root'], row['sid'], data['host_id'])
            # 卸载通知可能早于首次轮询。只在本机运行期记住已卸载对象，迟到请求不能复活它。
            if op == 'detach':
                self.detached_hosts.add(binding)
                if host and host['host_id'] == data['host_id']:
                    self._detach(row['key'])
                return {}
        if not _project_ok(row):
            raise ValueError('unavailable')
        with self.monitor.lock:
            if generation is not None and generation != self.link.generation:
                raise ValueError('stale_connection')
            host = self._host(row)
            if (binding in self.detached_hosts or not self._ready(row)
                    or (host and host['host_id'] != data['host_id'])):
                raise ValueError('unavailable')
            if op == 'pull':
                job = self._pull(row, host, data)
            elif not host:
                raise ValueError('unavailable')
            elif op == 'finish':
                job = host.get('job')
                if (not job or not job['sent'] or job['done'].is_set() or job['item']['id'] != data['id']
                        or job['item']['expires_at'] <= time() or host['state'] != 'idle'):
                    raise ValueError('unavailable')
                job['result'] = data['result']
                job['done'].set()
                return {}
            else:
                args = data['command']
                action = args.get('op') if isinstance(args, dict) else None
                if (not isinstance(action, str) or action not in COMMAND_FIELDS
                        or args.keys() != {'op'} | COMMAND_FIELDS[action] or not valid_key(data['call_id'])
                        or host.get('pending_call') != data['call_id'] or host['turn_id'] != data['turn_id']):
                    raise ValueError('unavailable')
                host['calls'].add(host.pop('pending_call'))
        if op == 'pull':
            return self._issue(row, host, job)
        return command(row['key'], data['turn_id'], args)

    @staticmethod
    def _result(result):
        if not isinstance(result, dict):
            return False
        kind = result.get('kind')
        if kind == 'query':
            return result.keys() == {'kind', 'query'} and isinstance(result['query'], dict)
        try:
            _body(result.get('body'))
        except ValueError:
            return False
        if kind in ('answer', 'question'):
            return result.keys() == {'kind', 'body'}
        return (kind == 'proposal' and result.keys() == {'kind', 'operation', 'body'}
                and isinstance(result['operation'], dict))

    def inspect_message(self, row: dict, event: dict) -> dict:
        if row['runtime'] != 'dsh' or not _project_ok(row):
            raise ValueError('unavailable')
        with self.monitor.lock:
            if not self._ready(row):
                raise ValueError('unavailable')
            host = self._host(row)
            if not host:
                raise ValueError('closed')
            if host.get('job') or host['state'] != 'idle':
                raise ValueError('busy')
            item = dict(id=uuid4().hex, body=_body(event['body']), expires_at=event['expires_at'] - _offset(self.link, True),
                        clarifications=event.get('clarifications', []), queries=event.get('queries', []))
            job = host['job'] = dict(item=item, event=event, done=Event(), sent=False)
        try:
            while time() < item['expires_at']:
                job['done'].wait(min(.5, item['expires_at'] - time()))
                if not _project_ok(row):
                    break
                with self.monitor.lock:
                    if self._host(row) is not host or not self._ready(row) or time() >= item['expires_at']:
                        break
                    if not job['done'].is_set():
                        continue
                result = job.get('result')
                if result == dict(error='busy'):
                    raise ValueError('busy')
                if self._result(result) and self.link.check(event) is True and _project_ok(row):
                    with self.monitor.lock:
                        if (self._host(row) is host and self._ready(row) and host['state'] == 'idle'
                                and time() < item['expires_at']):
                            return result
                break
            raise ValueError('unavailable')
        finally:
            with self.monitor.lock:
                host.pop('job', None)

    def verify_work(self, row, event):
        # 实测两个原端都无法保证在全部真实工具执行前阻断，不能签发任何工作范围。
        return []

    def execute(self, row: dict, event: dict, before_tool) -> dict:
        return dict(state='unavailable')


class Collaboration:
    actions = MANAGEMENT.keys() | AGENT_FILES.keys()

    def __init__(self, monitor, link, runtime):
        self.monitor = monitor
        self.link = link
        self.runtime = runtime
        self.records = {}
        self.workers = {}
        self._expired = {}
        self._pending = {}
        self.notify = None
        self._notified = set()
        self._calls = {}
        self._tokens = {}
        self._generation = None
        self._stop = Event()
        self._changed = Event()
        self._idle = Condition(monitor.lock)
        self._thread = None

    def start(self, port):
        self._port = port
        self._refresh()

    def _refresh(self):
        """实例变化即废止原命令、插件路由和等待中的受限推理。未登录时不启动轮询。"""
        with self.monitor.lock:
            enabled = bool(self.link.scope and self.link.error != 'logout_pending' and not self._stop.is_set())
            # 登录在网络调用之前切换代次。旧轮询可能已见到新代次，尚未见到新登录。
            if self._generation == self.link.generation and enabled == bool(self._tokens):
                return
            self._tokens.clear()
            for key in list(self.runtime.hosts):
                self.runtime._detach(key)
            folder = self.monitor.path.parent / 'collaboration'
            tokens = {}
            for action, name in AGENT_FILES.items():
                path = folder / name
                try:
                    if not enabled:
                        path.unlink(missing_ok=True)
                        continue
                    token = secrets.token_urlsafe(32)
                    write_json(path, dict(port=self._port, token=token))
                    tokens[action] = token
                except OSError:
                    # 路由文件被占用时也必须废止旧凭据，不能妨碍退出或关闭监控库。
                    continue
            if tokens.keys() == AGENT_FILES.keys():
                self._tokens = tokens
            self._generation = self.link.generation
            if enabled and not self._thread:
                self._thread = Thread(target=self._run, daemon=True)
                self._thread.start()

    def credential(self, action):
        with self.monitor.lock:
            if (self._stop.is_set() or self._generation != self.link.generation
                    or not self.link.scope or self.link.error == 'logout_pending'):
                return None
            return self._tokens.get(action)

    def _run(self):
        while True:
            self._changed.clear()
            if self._stop.is_set():
                return
            try:
                for event in self.link.sync_once():
                    try:
                        self.receive(event)
                    except (ValueError, sqlite3.Error):
                        continue
                self._refresh()
                self.tick(time())
                self._announce()
            except (OSError, ValueError, RuntimeError, sqlite3.Error):
                # 网络和存储故障均留待下轮同步。请求或原端异常可能含私密资料，不记录正文。
                pass
            with self.monitor.lock:
                enabled = self.link.scope and self.link.error != 'logout_pending'
                delay = .1 if self.link.online else 1
            self._changed.wait(delay if enabled else None)

    def _announce(self):
        if not self.notify:
            return
        with self.monitor.lock:
            notices = {(mid, rec.get('decision_id')) for mid, rec in self.records.items()
                       if rec['incoming'] and (rec['state'] == 'waiting_open' or (
                           rec['state'] == 'waiting_confirmation' and rec.get('decision_id')))
                       and self._current(rec)}
        if notices - self._notified:
            self.notify()
        self._notified = notices

    def close(self):
        if self._stop.is_set():
            return
        self._stop.set()
        self._changed.set()
        self.link.close()
        self._refresh()
        if self._thread:
            self._thread.join()
        self.tick(time())
        with self._idle:
            self._idle.wait_for(lambda: not self.workers)

    def _state(self):
        """调用者持锁。只投影当前账号与本机配对，排除工作授权、原生标识和调用资料。"""
        link = self.link
        url, user_id, device_id = link.scope or ('', '', '')
        error = link.error or ('credentials_unavailable' if link.scope and not self._tokens else '')
        connection = dict(url=url, user_id=user_id, device_id=device_id, online=link.online, error=error, revocations=[])
        state = dict(connection=connection, devices=[], cards=[], pairs=[], pending=[], messages=[])
        if not link.scope or link.error == 'logout_pending':
            return state
        db = self.monitor.db
        connection['revocations'] = device_pairs.pending(db, link.scope)
        state['devices'] = [dict(device_id=d['device_id'], name=d['name'], online=link.online and d['online'])
                            for d in link.devices]
        # 本机档位、标题和版本以本机库为准，不让上轮名片覆盖刚保存的设置。
        published = {c['agent_id']: c for c in link.cards if c['device_id'] == device_id}
        with db:
            local = device_pairs.cards(db, link.scope, self.monitor.rows)
        keys = {b['agent_id']: k for k, b in device_pairs.bindings(db, link.scope).items()}
        for card in local:
            card['key'] = keys[card['agent_id']]
            probe = published.get(card['agent_id'])
            row = self.monitor.rows[card['key']]
            if probe and link.online and row['status'] == 'ready' and row['archived'] is False:
                card.update(state=probe['state'], capabilities=probe['capabilities'])
        state['cards'] = local + [c for c in link.cards if c['device_id'] != device_id and link.online]
        fields = ('key', 'agent_id', 'peer_device_id', 'peer_agent_id', 'pair_id', 'revision')
        state['pairs'] = [{k: edge[k] for k in fields} for edge in device_pairs.connections(db, link.scope)]
        state['messages'] = [dict(m) for m in db.execute("""SELECT seq,created,pair_id,message_id,event_id,
            incoming,kind,body,ref,m.state,t.state AS work_state FROM device_messages m
            JOIN device_bindings USING(agent_id) LEFT JOIN device_tasks t USING(agent_id,pair_id,message_id)
            WHERE center_url=? AND user_id=? AND device_id=? ORDER BY seq""", link.scope)]
        latest = {}
        for message in state['messages']:
            message['incoming'] = bool(message['incoming'])
            latest[message['pair_id'], message['message_id']] = message, message.pop('work_state')
        # 异常退出时可能来不及落盘中断标记。只修正最后一条进度的展示，保留历史事件和终态。
        for (pair_id, mid), (message, work_state) in latest.items():
            if message['kind'] == 'result' or message['state'] == 'expired':
                continue
            rec = self.records.get(mid)
            if rec and rec['event']['pair_id'] == pair_id and self._current(rec):
                continue
            uncertain = message['state'] in ('running', 'unknown') or work_state in ('submitted', 'running', 'unknown')
            message['state'] = 'unknown' if uncertain else 'interrupted'
        for rec in self.records.values():
            if (not rec['incoming'] or rec['state'] != 'waiting_confirmation' or not rec.get('decision_id')
                    or rec['deadline'] <= time() or not self._current(rec) or self._policy(rec) == 'deny'):
                continue
            fields = ('message_id', 'pair_id', 'source', 'target', 'body')
            item = {k: rec['event'][k] for k in fields}
            state['pending'].append(dict(item, key=rec['key'], expires_at=rec['deadline'], decision_id=rec['decision_id'],
                                         operations=deepcopy(rec['operations'])))
        return state

    def handle(self, action: str, data: dict, *, credential=None) -> dict:
        if (self._stop.is_set() or action not in self.actions or not isinstance(data, dict)
                or action in MANAGEMENT and data.keys() != MANAGEMENT[action]):
            raise ValueError('invalid_request')
        try:
            with self.monitor.lock:
                if action in AGENT_FILES and (not credential or credential != self._tokens.get(action)
                                              or self._generation != self.link.generation):
                    raise PermissionError()
                if action == 'device_state':
                    return self._state()
                if self.link.error == 'logout_pending' and action != 'device_logout':
                    return dict(error='logout_pending')
                if action != 'device_login' and not self.link.scope:
                    return dict(error='invalid_credentials')
                generation = self.link.generation
                if action == 'device_policy':
                    if not all(map(valid_key, data.values())):
                        raise ValueError('invalid_policy')
                    with self.monitor.db as db:
                        revision = device_pairs.set_policy(db, self.link.scope, **data)
                    if data['policy'] == 'deny':
                        # 数据库已撤销登记过的任务。尚在队列中的批准和待办也须在释放锁前废止。
                        for rec in self.records.values():
                            if (rec['incoming'] and rec['key'] == data['key'] and 'summary' in rec
                                    and rec['scope'] == self.link.scope and rec['generation'] == generation):
                                rec['denied'] = True
                                rec.pop('approval', None)
                                rec.pop('decision_id', None)
                                rec.pop('requested', None)
                                if rec.get('tool_gate'):
                                    self._resume(rec, False)
                    return dict(card_revision=revision)
            if action == 'device_login':
                return self.link.login(**data)
            if action in REQUESTS:
                return self.link.request(REQUESTS[action], data)
            if action == 'device_decide':
                self.decide(**data)
                return {}
            if action == 'device_plugin':
                return self.runtime.plugin(data, lambda *args: self._command(generation, *args), generation=generation)
            return self._codex(generation, data)
        except ValueError as exc:
            code = str(exc)
            return dict(error=code if code.isascii() and code.isidentifier() else 'invalid_request')
        finally:
            if action != 'device_state':
                self._refresh()
                if action in MANAGEMENT:
                    self._changed.set()

    def _codex(self, generation, data):
        op = data.get('op')
        identity = {'op', 'runtime', 'sid', 'home', 'cwd'}
        if (not isinstance(op, str) or op not in COMMAND_FIELDS or data.keys() != identity | COMMAND_FIELDS[op]
                or not all(isinstance(data[k], str) for k in identity) or data['runtime'] != 'codex'):
            raise ValueError('unauthorized')
        cwd = native_path(data['cwd'])
        with self.monitor.lock:
            matches = [dict(row) for row in self.monitor.rows.values() if row['runtime'] == 'codex'
                       and row['sid'] == data['sid'] and native_path(row['home']) == native_path(data['home'])
                       and '..' not in cwd.parts and cwd.is_relative_to(native_path(row['root']))
                       and row['status'] == 'ready' and row['archived'] is False]
        if len(matches) != 1:
            raise ValueError('unauthorized')
        row, = matches
        target = data.get('pair_id', data.get('question_id', data.get('message_id', '')))
        invocation = codex_collaboration.invocation(row, op, target, data.get('body'))
        if not invocation:
            raise ValueError('unauthorized')
        turn_id, call_id = invocation
        with self.monitor.lock:
            now = monotonic()
            self._calls = {k: expiry for k, expiry in self._calls.items() if expiry > now}
            key = row['key']
            if (key, call_id) in self._calls:
                raise ValueError('unauthorized')
            # 原命令只在最近 90 秒内有效。先占用调用号，网络回包丢失也不能重发。
            self._calls[key, call_id] = now + 100
        return self._command(generation, key, turn_id, data, call_id)

    def _command(self, generation, key, turn_id, args, call_id=None):
        op = args['op']
        with self.monitor.lock:
            row = self.monitor.rows.get(key)
            if not row or not self.link.scope or generation != self.link.generation:
                raise ValueError('unavailable')
            row = dict(row)
        if not self._turn_active(row, turn_id):
            raise ValueError('inactive')
        if op in ('pairs', 'result'):
            _check_invocation(row, turn_id, call_id, op, args.get('message_id', ''))
        with self.monitor.lock:
            link = self.link
            if not link.scope or generation != link.generation or self._stop.is_set():
                raise ValueError('unavailable')
            if op == 'pairs':
                cards = {(c['device_id'], c['agent_id']): c for c in link.cards}
                devices = {d['device_id']: d['name'] for d in link.devices}
                pairs = []
                for edge in device_pairs.connections(self.monitor.db, link.scope):
                    if edge['key'] != key or not edge['project_verified']:
                        continue
                    device = edge['peer_device_id']
                    card = cards.get((device, edge['peer_agent_id']), {})
                    pairs.append(dict(pair_id=edge['pair_id'], device=devices.get(device, device),
                                      name=card.get('name', ''), runtime=card.get('runtime', ''),
                                      project_label=card.get('project_label', ''), short_id=edge['peer_agent_id'][:8],
                                      state=card.get('state', 'unavailable') if link.online else 'offline'))
                return dict(pairs=pairs)
            if op == 'respond':
                mid = next((m for m, rec in self.records.items() if rec['key'] == key and not rec['incoming']
                            and rec['question_id'] == args['question_id']), None)
        if op == 'send':
            return dict(message_id=self.send(key, args['pair_id'], args['body'], turn_id,
                                             generation=generation, call_id=call_id))
        if op == 'respond':
            self.respond(key, args['question_id'], args['body'], turn_id, call_id=call_id)
            return dict(message_id=mid)
        if op == 'result':
            return self.collect(key, args['message_id'], generation=generation)
        raise ValueError('invalid_request')

    def _route(self, pair_id, incoming):
        """锁内从当前作用域重建路由，不能从来件或旧名片选择目标。"""
        db, link = self.monitor.db, self.link
        if not db or not link.online:
            return None
        edge = next((e for e in device_pairs.connections(db, link.scope) if e['pair_id'] == pair_id), None)
        if not edge or not edge['project_verified']:
            return None
        row = self.monitor.rows.get(edge['key'])
        if (not row or row['status'] != 'ready' or row['archived'] is not False
                or row['root'] != edge['root'] or row['project'] != edge['project']):
            return None
        peer = next((d for d in link.devices if d['device_id'] == edge['peer_device_id'] and d['online']), None)
        if not peer or not peer['instance_id'] or not link.instance_id:
            return None
        local = dict(device_id=link.scope[2], agent_id=edge['agent_id'])
        remote = dict(device_id=peer['device_id'], agent_id=edge['peer_agent_id'])
        source, target = (remote, local) if incoming else (local, remote)
        route = dict(pair_id=pair_id, revision=edge['revision'], source=source, target=target,
                     source_instance=peer['instance_id'] if incoming else link.instance_id,
                     target_instance=link.instance_id if incoming else peer['instance_id'])
        return dict(row), route

    def _new(self, row, event, incoming, turn_id=None):
        return dict(key=row['key'], scope=self.link.scope, generation=self.link.generation,
                    deadline=event['expires_at'] - _offset(self.link, incoming),
                    incoming=incoming, event=event, state='receiving' if incoming else 'sent',
                    turn_id=turn_id, body='', question_id=None, clarifications=[])

    def _current(self, rec):
        """调用者持锁。对耗时操作返回的旧引用再次校验，失效时不得投递或回传。"""
        if self.records.get(rec['event']['message_id']) is not rec:
            return None
        return self._bound(rec)

    def _bound(self, rec):
        root = rec['event']
        if rec['scope'] != self.link.scope or rec['generation'] != self.link.generation:
            return None
        current = self._route(root['pair_id'], rec['incoming'])
        if not current or any(root[k] != v for k, v in current[1].items()):
            return None
        return current[0]

    def _drop(self, rec, state):
        # 仅标记本机进度，不伪造对端的终态事件或回执。
        root = rec['event']
        if self.records.get(root['message_id']) is not rec:
            return
        agent = root['target' if rec['incoming'] else 'source']['agent_id']
        with self.monitor.db as db:
            db.execute("""UPDATE device_messages SET state=? WHERE seq=(
                       SELECT MAX(seq) FROM device_messages WHERE agent_id=? AND pair_id=? AND message_id=?)""",
                       (state, agent, root['pair_id'], root['message_id']))
            if 'task_id' in rec:
                db.execute('UPDATE device_tasks SET state=? WHERE task_id=?', (state, rec['task_id']))
        if rec.get('tool_gate'):
            self._resume(rec, False)
        if not rec.get('posting'):
            self._pending.pop(root['message_id'], None)
        del self.records[root['message_id']]
        if state == 'expired' and not rec['incoming']:
            # 本机停止等待，但 Center 可能已登记开始。仅保留原实例的关联信息，不保留正文或原生轮次。
            self._expired[root['message_id']] = dict(rec, event=dict(root, body=''), state='expired',
                                                    body='', turn_id=None, question_id=None, clarifications=[])

    def _live(self, rec, now):
        if not self.monitor.db:
            return None
        row = self._current(rec)
        if not row:
            self._drop(rec, 'unknown' if rec['state'] in ACTIVE_WORK or rec.get('tool_gate') else 'interrupted')
            return None
        if 'task_id' in rec and self._withdrawn(rec):
            if rec.get('released'):
                self._drop(rec, 'unknown')
                return None
            rec['denied'] = True
        if rec.get('tool_gate') and (now >= rec['deadline'] or rec.get('denied')):
            self._resume(rec, False)
        if now >= rec['deadline'] and rec['state'] not in ACTIVE_WORK:
            self._drop(rec, 'expired')
            return None
        return row

    def _turn_active(self, row, turn_id):
        try:
            return _project_ok(row) and self.runtime.turn_active(row, turn_id) is True
        except (AttributeError, OSError, ValueError, RuntimeError):
            return False

    def send(self, key: str, pair_id: str, body: str, turn_id: str, *, generation=None, call_id=None) -> str:
        _body(body)
        if not valid_key(pair_id) or not isinstance(turn_id, str) or not turn_id.strip():
            raise ValueError('invalid_request')
        with self.monitor.lock:
            if generation is not None and generation != self.link.generation:
                raise ValueError('stale_connection')
            current = self._route(pair_id, False)
            if not current or current[0]['key'] != key:
                raise ValueError('unavailable')
            row, route = current
            generation = self.link.generation
        if not self._turn_active(row, turn_id):
            raise ValueError('inactive')
        _check_invocation(row, turn_id, call_id, 'send', pair_id, body)
        with self.monitor.lock:
            current = self._route(pair_id, False)
            if not current or current[1] != route or generation != self.link.generation:
                raise ValueError('unavailable')
            mid = uuid4().hex
            root = dict(route, kind='message', event_id=mid, message_id=mid, body=body,
                        turn_id=uuid4().hex, expires_at=time() + _offset(self.link, False) + LIFETIME)
            with self.monitor.db as db:
                if not device_pairs.record(db, self.link.scope, root):
                    raise ValueError('unavailable')
            rec = self.records[mid] = self._new(row, root, False, turn_id)
        self._post(rec, root, command=True)
        return mid

    def _post(self, rec, event, *, command=False):
        try:
            self.link.request('send', dict(event=event))
        except ValueError:
            with self.monitor.lock:
                if rec and self.monitor.db:
                    self._drop(rec, 'unknown' if rec['state'] == 'running' or rec.get('tool_gate') else 'interrupted')
            if command:
                raise

    def _flush(self, mid, now):
        """按入库顺序发回。发送前无法读库、明确队满或限流时，保留同号事件待下次复核。"""
        with self.monitor.lock:
            pending = self._pending.get(mid)
            if not pending:
                return
            rec, events = pending
            if rec.get('posting'):
                return
            try:
                bound = self._bound(rec)
            except sqlite3.Error:
                return
            if not bound:
                del self._pending[mid]
                return
            if now >= rec['deadline']:
                events[:] = [e for e in events if rec['state'] in ACTIVE_WORK
                             and (e.get('state') == 'running' or e['kind'] == 'result')]
                if not events:
                    del self._pending[mid]
                    return
            event = events[0]
            rec['posting'] = True
        attempted = False
        try:
            if 'task_id' in rec:
                if self.link.check(rec['event']) is not True:
                    raise ValueError('unavailable')
                # 发送期间和队满重试时都可能撤权。没有放行过工具时仅可发送本机拒绝说明。
                with self.monitor.lock:
                    refusal = (event.get('state') == 'declined' and not rec.get('released')
                               and (rec['state'] not in ACTIVE_WORK or rec.get('local_refusal')))
                    if not self._bound(rec) or (self._withdrawn(rec) and not refusal):
                        raise ValueError('unavailable')
            attempted = True
            self.link.request('send', dict(event=event))
        except (ValueError, sqlite3.Error) as exc:
            with self.monitor.lock:
                rec.pop('posting')
                if isinstance(exc, sqlite3.Error) and not attempted:
                    return
                if isinstance(exc, ValueError) and str(exc) in ('busy', 'rate_limited'):
                    return
                # 旧状态在请求途中到期，不撤销其后已登记工作的运行通知和结果。
                if (str(exc) == 'expired' and rec['state'] in ACTIVE_WORK
                        and event['kind'] == 'status' and event['state'] != 'running'):
                    events.pop(0)
                    if not events:
                        del self._pending[mid]
                    return
                del self._pending[mid]
                if self.monitor.db:
                    self._drop(rec, 'unknown' if rec['state'] in ACTIVE_WORK or rec.get('tool_gate') else 'interrupted')
            return
        with self.monitor.lock:
            rec.pop('posting')
            events.pop(0)
            if not events:
                del self._pending[mid]
        if event['kind'] == 'received':
            self._admit(rec)

    def _advance(self, rec, event):
        kind = event['kind']
        if kind == 'result':
            del self.records[event['message_id']]
        elif kind == 'question':
            rec.update(state='question', question_id=event['event_id'], body=event['body'])
        elif kind == 'supplement':
            rec['clarifications'].append(dict(question=rec['body'], supplement=event['body']))
            rec.update(state='received', question_id=None, body='')
        else:
            rec.update(state=event.get('state', kind), body=event['body'])

    def _emit(self, rec, kind, body='', **fields):
        event = _reply(rec['event'], kind, body, **fields)
        with self.monitor.lock:
            if not self._live(rec, time()):
                return
            if rec['state'] == 'declining' and fields.get('state') != 'declined':
                return
            if kind == 'status' and rec['state'] == fields['state']:
                return
            with self.monitor.db as db:
                if not device_pairs.record(db, rec['scope'], event):
                    return
            self._advance(rec, event)
            # 终态已在本机落库，待发事件不参与调度，不能因网络重试再次执行。
            mid = event['message_id']
            events = self._pending.setdefault(mid, (rec, []))[1]
            events.append(event)
            if len(events) > 1:
                return
        self._flush(mid, time())

    def respond(self, key: str, question_id: str, body: str, turn_id: str, *, call_id=None) -> None:
        _body(body)
        with self.monitor.lock:
            rec = next((r for r in self.records.values() if not r['incoming'] and r['key'] == key
                        and r['question_id'] == question_id and r['turn_id'] == turn_id), None)
            row = rec and self._live(rec, time())
        if not row or not question_id or not self._turn_active(row, turn_id):
            raise ValueError('inactive')
        _check_invocation(row, turn_id, call_id, 'respond', question_id, body)
        self._supplement(rec, question_id, body)

    def _supplement(self, rec, question_id, body):
        event = _reply(rec['event'], 'supplement', body, ref=question_id)
        with self.monitor.lock:
            if not self._live(rec, time()) or not question_id or rec['question_id'] != question_id:
                raise ValueError('unavailable')
            with self.monitor.db as db:
                if not device_pairs.record(db, rec['scope'], event):
                    raise ValueError('unavailable')
            self._advance(rec, event)
        self._post(rec, event, command=True)

    def _matches(self, rec, event):
        root, kind = rec['event'], event['kind']
        if any(event[k] != root[k] for k in ('turn_id', 'expires_at', 'pair_id', 'revision')):
            return False
        if rec['incoming']:
            return kind == 'supplement' and event['ref'] == rec['question_id']
        if kind == 'received':
            return rec['state'] == 'sent'
        if kind == 'result':
            return True
        if rec['state'] in ('running', 'question'):
            return False
        if kind == 'question':
            return event['ref'] == root['message_id'] and rec['state'] != 'waiting_confirmation'
        return kind == 'status'

    def receive(self, event: dict) -> None:
        now = time()
        with self.monitor.lock:
            server_now = now + _offset(self.link, True)
            if not _valid(event, server_now):
                return
            event = deepcopy(event)
            mid, kind = event['message_id'], event['kind']
            current = self._route(event['pair_id'], True)
            if not current or any(event[k] != v for k, v in current[1].items()):
                return
            rec = self.records.get(mid)
            if kind == 'message':
                if server_now >= event['expires_at']:
                    return
                receipt = _reply(event, 'received')
                with self.monitor.db as db:
                    fresh = device_pairs.record(db, self.link.scope, event)
                    if fresh:
                        if rec or not device_pairs.record(db, self.link.scope, receipt):
                            raise ValueError('event_conflict')
                    elif not db.execute("""SELECT 1 FROM device_seen WHERE agent_id=? AND pair_id=?
                                        AND event_id=? AND kind='received' AND incoming=0""",
                                        (event['target']['agent_id'], event['pair_id'], receipt['event_id'])).fetchone():
                        return
                if fresh:
                    rec = self.records[mid] = self._new(current[0], event, True)
                    self._pending[mid] = rec, [receipt]
                pending = self._pending.get(mid)
                retry_receipt = pending and pending[1][0] == receipt
            else:
                # 仅 Center 已登记开始的工作允许在到期后投递运行通知和结果。
                progress = kind == 'result' or event.get('state') == 'running'
                if not rec and progress:
                    rec = self._expired.get(mid)
                if not rec or not self._matches(rec, event):
                    return
                if not (self._bound(rec) if progress else self._live(rec, now)):
                    return
                with self.monitor.db as db:
                    if not device_pairs.record(db, rec['scope'], event):
                        return
                if rec['state'] == 'expired':
                    self.records[mid] = self._expired.pop(mid)
                if kind != 'supplement' or event['body'] != TURN_ENDED:
                    self._advance(rec, event)
                    return
                # 终止补充不入推理上下文，保持原反问占位，避免并发 tick 二次投递。
                question = rec['body']
                rec['question_id'] = None

        if kind == 'supplement':
            text = f'资料不足，无法继续。{question}'
            self._emit(rec, 'result', text.encode()[:8192].decode(errors='ignore'), state='unavailable')
            return
        if retry_receipt:
            self._flush(mid, time())
        else:
            self._post(None, receipt)

    def _admit(self, rec):
        with self.monitor.lock:
            now = time()
            row = self._live(rec, now)
            if not row or rec['state'] != 'receiving':
                return
            # 先收后 tick 时，上一轮可能刚刚到期。旧记录不能占队列或造成互等。
            active = [r for r in list(self.records.values())
                      if r['key'] == rec['key'] and (r is rec or self._live(r, now))]
            ahead = [r for r in active[:active.index(rec)] if r['incoming']]
            # 同一原轮可能正在经另一条配对等待答复，继续排队可造成多会话循环。
            reverse = [r for r in active if not r['incoming']
                       and r['state'] not in ('running', 'waiting_confirmation')]
        if len(ahead) > QUEUE_LIMIT or any(self._turn_active(row, r['turn_id']) for r in reverse):
            self._emit(rec, 'result', state='busy')
        elif any(r['state'] != 'waiting_confirmation' for r in ahead):
            self._emit(rec, 'status', state='queued')
        else:
            with self.monitor.lock:
                rec['state'] = 'received'

    def collect(self, key: str, message_id: str, *, generation=None) -> dict:
        """仅发起会话可领取，终态只读本地保留的摘要，不依赖原命令继续运行。"""
        with self.monitor.lock:
            if generation is not None and generation != self.link.generation:
                raise ValueError('stale_connection')
            if not self.link.scope or not valid_key(message_id) or not valid_key(key):
                raise ValueError('unavailable')
            binding = device_pairs.bindings(self.monitor.db, self.link.scope).get(key)
            if not binding or not binding['project_verified']:
                raise ValueError('unavailable')
            rec = self.records.get(message_id)
            if rec and not rec['incoming'] and rec['key'] == key and self._live(rec, time()):
                result = dict(message_id=message_id, state=rec['state'], body=rec['body'],
                              expires_at=rec['deadline'])
                if rec['question_id']:
                    result['question_id'] = rec['question_id']
                return result
            latest = self.monitor.db.execute("""SELECT m.kind,m.state,m.body FROM device_messages m
                    JOIN device_bindings b USING(agent_id)
                    JOIN device_seen s ON s.agent_id=m.agent_id AND s.pair_id=m.pair_id AND s.event_id=m.message_id
                    WHERE b.center_url=? AND b.user_id=? AND b.device_id=? AND b.key=? AND m.message_id=?
                    AND s.kind='message' AND s.incoming=0 ORDER BY m.seq DESC LIMIT 1""",
                    (*self.link.scope, key, message_id)).fetchone()
            if not latest:
                raise ValueError('unavailable')
            if latest['kind'] == 'result':
                return dict(message_id=message_id, state=latest['state'], body=latest['body'])
            if latest['state'] == 'expired':
                # 保留已收到的查询摘要，不从本机超时推断对端是否已开始执行。
                body = latest['body'] if latest['kind'] == 'status' else ''
                return dict(message_id=message_id, state='expired', body=body)
            state = 'unknown' if latest['state'] in ('running', 'unknown') else 'interrupted'
            return dict(message_id=message_id, state=state, body=UNKNOWN if state == 'unknown' else '')

    def _policy(self, rec):
        binding = self.monitor.db.execute("""SELECT policy,denial FROM device_bindings
            LEFT JOIN device_denials USING(agent_id)
            WHERE center_url=? AND user_id=? AND device_id=? AND key=? AND agent_id=?""",
            (*rec['scope'], rec['key'], rec['event']['target']['agent_id'])).fetchone()
        # 首次审查之后即便同一轮调度内先拒绝再放开，之前的决定也已失效。
        if not binding or rec.setdefault('denial', binding['denial']) != binding['denial']:
            return 'deny'
        return binding['policy']

    def _withdrawn(self, rec):
        return self._policy(rec) == 'deny' or bool(self.monitor.db.execute(
            'SELECT 1 FROM device_tasks WHERE task_id=? AND revoked=1', (rec['task_id'],)).fetchone())

    def _authorize_work(self, rec, row, operation, operations):
        """锁内逐项核对。operations 只能来自本机核验器，不能采用推理提案附带的范围。"""
        current = self._live(rec, time())
        if not current or not rec['incoming'] or _identity(current) != _identity(row):
            return 'unavailable'
        # 拒绝已经消费了决定编号，终态回传前也不能重新进入自动放行。
        if (rec['state'] == 'declining' or rec.get('denied')
                or (rec['state'] == 'waiting_confirmation' and not rec.get('decision_id'))):
            return 'deny'
        try:
            scope = _work_scope(rec, current, operation, operations)
        except ValueError:
            return 'unavailable'
        policy = self._policy(rec)
        # 放宽档位不追认正在等待的任务，改变范围后也不可恢复旧同意。
        if rec.get('decision_id'):
            return 'deny' if policy == 'deny' else 'wait'
        if policy == 'deny' or rec.get('approval') != scope:
            rec.pop('approval', None)
        action = collaboration_guard.authorize(policy, 'work', rec.get('approval') == scope)
        rec.update(operation=deepcopy(operation), operations=deepcopy(operations))
        if action == 'wait':
            rec.update(decision_id=uuid4().hex, requested=scope)
        return action

    def decide(self, message_id: str, decision_id: str, allow: bool) -> None:
        """仅由接收端工作台调用。两窗口竞争时只消费一次，不在工作台线程投递工作。"""
        if not valid_key(message_id) or not valid_key(decision_id) or type(allow) is not bool:
            raise ValueError('invalid_decision')
        with self.monitor.lock:
            rec = self.records.get(message_id)
            if (not rec or not rec['incoming'] or rec['state'] != 'waiting_confirmation'
                    or rec.get('decision_id') != decision_id):
                raise ValueError('stale_decision')
            row = self._live(rec, time())
            if not row or rec['state'] != 'waiting_confirmation' or self._policy(rec) == 'deny':
                raise ValueError('stale_decision')
            if allow and _work_scope(rec, row, rec['operation'], rec['operations']) != rec['requested']:
                raise ValueError('stale_decision')
            del rec['decision_id']
            scope = rec.pop('requested')
            if rec.get('tool_gate'):
                if allow:
                    rec['approval'] = scope
                self._resume(rec, allow)
                return
            if allow:
                rec.update(approval=scope, state='received')
                return
            rec['state'] = 'declining'
        self._decline(rec)

    def _decline(self, rec):
        names = dict.fromkeys(WORK_NAMES[op['tool']] for op in rec.get('operations', []))
        text = f'未执行{"、".join(names) or "所请求的工作"}。' + rec['summary']
        self._emit(rec, 'result', text.encode()[:8192].decode(errors='ignore'), state='declined')

    def tick(self, now: float) -> None:
        checks, declines = [], []
        with self.monitor.lock:
            for mid, rec in list(self._expired.items()):
                if not self._bound(rec):
                    del self._expired[mid]
            pending = list(self._pending)
        for mid in pending:
            self._flush(mid, now)
        with self.monitor.lock:
            occupied = set(self.workers)
            for rec in list(self.records.values()):
                row = self._live(rec, now)
                if not row:
                    continue
                if not rec['incoming']:
                    if rec['question_id']:
                        checks.append((rec, row, rec['question_id']))
                    continue
                key = rec['key']
                if rec['state'] == 'declining':
                    continue
                # 已同意的工作也可能在等空闲或手动打开。先撤销同意，再在锁外回传终态。
                if ('summary' in rec and rec['state'] not in ACTIVE_WORK
                        and (rec.get('denied') or self._policy(rec) == 'deny')):
                    rec['state'] = 'declining'
                    rec.pop('approval', None)
                    rec.pop('decision_id', None)
                    rec.pop('requested', None)
                    declines.append(rec)
                    continue
                if rec['state'] == 'waiting_confirmation' or key in occupied:
                    continue
                occupied.add(key)
                if (rec['event']['message_id'] in self._pending or rec['state'] in ACTIVE_WORK
                        or rec['state'] in ('receiving', 'question')):
                    continue
                self.workers[key] = rec
                Thread(target=self._process, args=(rec, row), daemon=True).start()
        for rec in declines:
            self._decline(rec)
        for rec, row, question_id in checks:
            if self._turn_active(row, rec['turn_id']):
                continue
            try:
                self._supplement(rec, question_id, TURN_ENDED)
            except ValueError:
                continue

    def _wait(self, rec, state, body=''):
        self._emit(rec, 'status', body, state=state)
        with self.monitor.lock:
            pending = [r for r in self.records.values() if r['incoming'] and r['key'] == rec['key']]
        if len(pending) > QUEUE_LIMIT:
            self._emit(pending[-1], 'result', state='busy')

    def _query(self, rec, query):
        if not self.link.check(rec['event']):
            raise ValueError('unavailable')
        with self.monitor.lock:
            row = self._live(rec, time())
            if not row:
                return
        result = collaboration_guard.read_local(row, query)
        if result['state'] == 'blocked':
            raise ValueError('unavailable')
        # 只在下一次受限推理时带上资料，继续使用本轮期限和执行位置。
        with self.monitor.lock:
            if self._live(rec, time()):
                rec.setdefault('queries', []).append(dict(query=query, result=result))

    def _review(self, rec, row, operation, summary):
        if collaboration_guard.classify(row, operation) != 'work' or self.link.check(rec['event']) is not True:
            raise ValueError('unavailable')
        with self.monitor.lock:
            if not self._live(rec, time()):
                return
        legacy = not hasattr(self.runtime, 'verify_work')
        # 本机适配器独立核实原始委托与原端能力。提案、查询、补充和自报权限不传给核验器。
        operations = None if legacy else deepcopy(self.runtime.verify_work(dict(row), deepcopy(rec['event'])))
        with self.monitor.lock:
            if not self._live(rec, time()):
                return
            rec['summary'] = summary
            if legacy and self._policy(rec) == 'confirm':
                # 旧受限适配器仅保留提案进度，不产生可用的决定编号。
                action = 'wait'
            else:
                action = self._authorize_work(rec, row, operation, operations)
        if action == 'wait':
            self._wait(rec, 'waiting_confirmation', summary)
        elif action == 'deny':
            self._decline(rec)
        elif action == 'proceed' and callable(getattr(self.runtime, 'execute', None)):
            self._execute(rec, row, operation)
        else:
            self._emit(rec, 'result', summary, state='unavailable')

    def _recheck(self, rec, row, operation, first=None):
        """从受信任的本机适配器重读条件，不能沿用审批前的查询或模型给出的判断。"""
        root = rec['event']
        if self.link.check(root) is not True:
            with self.monitor.lock:
                if self.monitor.db:
                    self._drop(rec, 'unknown' if rec.get('executing') else 'interrupted')
            raise ValueError('unavailable')
        if not _project_ok(row):
            raise ValueError('unavailable')
        operations = deepcopy(self.runtime.verify_work(dict(row), deepcopy(root)))
        scope = _work_scope(rec, row, operation, operations)
        # 原端可能已略过无需修改的步骤。临调用时按顺序重读，前面仍需执行就禁止越过。
        last = len(operations) - 1
        if first is not None:
            last = scope[-1].index(collaboration_guard.work_key(row, operation), first)
        required = False
        for index in range(first or 0, last + 1):
            condition = self.runtime.check_condition(dict(row), deepcopy(root), deepcopy(operations[index]))
            if condition not in ('proceed', 'satisfied'):
                raise ValueError('unavailable')
            if condition == 'proceed':
                if first is not None and index < last:
                    raise ValueError('unavailable')
                required = True
        return operations, required, last

    def _ready(self, rec, row, operation, *, submit=False):
        """首次持久占用和 Center 登记开始之后，都要核实授权和执行条件。"""
        root = rec['event']
        operations, required, _ = self._recheck(rec, row, operation)
        if submit:
            state = self.runtime.state(dict(row))
            if state in ('busy', 'closed'):
                self._wait(rec, 'queued' if state == 'busy' else 'waiting_open', rec['summary'])
                return False
            if state != 'idle':
                raise ValueError('unavailable')
        with self.monitor.lock:
            action = self._authorize_work(rec, row, operation, operations)
            if action == 'proceed' and required:
                if submit:
                    scope = _work_scope(rec, row, operation, operations)
                    with self.monitor.db as db:
                        changed = db.execute("""UPDATE device_tasks SET state='submitted'
                                             WHERE task_id=? AND state='reserved' AND revoked=0""", (rec['task_id'],))
                    if changed.rowcount:
                        rec.update(state='submitted', executing=scope)
                        return True
                    action = 'unknown'
                elif 'task_id' in rec:
                    return True
                else:
                    with self.monitor.db as db:
                        if not device_pairs.reserve(db, rec['scope'], root):
                            raise ValueError('unavailable')
                        task = db.execute("""SELECT task_id FROM device_tasks WHERE agent_id=? AND message_id=?""",
                                          (root['target']['agent_id'], root['message_id'])).fetchone()
                    rec['task_id'] = task['task_id']
                    return True
        if action == 'wait':
            self._wait(rec, 'waiting_confirmation', rec['summary'])
        elif action == 'deny':
            self._decline(rec)
        elif action == 'proceed' and not required:
            self._emit(rec, 'result', SATISFIED, state='completed')
        elif action == 'unknown':
            self._emit(rec, 'result', UNKNOWN, state='unknown')
        else:
            raise ValueError('unavailable')
        return False

    def _execute(self, rec, row, operation):
        if not self._ready(rec, row, operation):
            return
        root = rec['event']
        if self.link.check(root, start=True) is not True:
            raise ValueError('unavailable')
        if not self._ready(rec, row, operation, submit=True):
            return
        try:
            result = self.runtime.execute(dict(row), deepcopy(dict(root, task_id=rec['task_id'])), self.before_tool)
        except Exception:
            # 原端异常可能发生在工具执行之后。不可泄漏异常内容、重新投递或推断执行失败。
            result = None
        finally:
            with self.monitor.lock:
                scope = rec.pop('executing')
        if self.link.check(root) is not True:
            with self.monitor.lock:
                if self.monitor.db:
                    self._drop(rec, 'unknown')
            return
        with self.monitor.lock:
            if not self._live(rec, time()):
                return
            state, body = self._outcome(rec, result, len(scope[-1]))
        self._emit(rec, 'result', body, state=state)

    def _outcome(self, rec, result, expected):
        """仅认可同一任务及原生轮次的最终摘要。被拦截的调用不能靠原端声称成功。"""
        if (rec.get('failed') or not isinstance(result, dict) or result.get('task_id') != rec['task_id']
                or not valid_key(result.get('native_turn'))):
            return 'unknown', UNKNOWN
        with self.monitor.db as db:
            if not device_pairs.bind_turn(db, rec['task_id'], result['native_turn']):
                return 'unknown', UNKNOWN
            count, skipped = db.execute('SELECT count(*),sum(skipped) FROM device_calls WHERE task_id=?',
                                        (rec['task_id'],)).fetchone()
        if rec.get('denied'):
            rec['local_refusal'] = True
            text = RUNNING + '后续操作未执行。' if count > (skipped or 0) else '未执行所请求的工作。'
            return 'declined', (text + rec['summary']).encode()[:8192].decode(errors='ignore')
        if count == skipped == expected:
            return 'completed', SATISFIED
        state = result.get('state')
        if state == 'completed' and count != expected:
            return 'unknown', UNKNOWN
        if state not in ('completed', 'declined', 'unavailable'):
            return 'unknown', UNKNOWN
        return state, _body(result.get('body', ''))

    def before_tool(self, message_id: str, operation: dict) -> bool:
        """本机原端回调。实际参数来自当前原生工具事件，任务号和调用号不得由模型代填。"""
        if not valid_key(message_id) or not isinstance(operation, dict):
            return False
        operation = deepcopy(operation)
        task, turn, call = (operation.pop(k, None) for k in ('task_id', 'native_turn', 'call_id'))
        if not all(valid_key(k) for k in (task, turn, call)):
            return False
        with self.monitor.lock:
            rec = self.records.get(message_id)
            if (not rec or not rec.get('executing') or rec.get('checking') or rec.get('denied') or rec.get('failed')
                    or rec.get('task_id') != task or rec['state'] not in ACTIVE_WORK):
                return False
            rec['checking'] = True
        try:
            with self.monitor.lock:
                row = self._live(rec, time())
                if not row or rec.get('denied'):
                    return False
                started = rec['state'] == 'submitted'
                if started:
                    # 只有可信原端提供同一任务的原生轮次和工具事件，才证实工作已经开始。
                    with self.monitor.db as db:
                        if not device_pairs.bind_turn(db, task, turn):
                            return False
                        db.execute("UPDATE device_tasks SET state='running' WHERE task_id=?", (task,))
            if started:
                self._emit(rec, 'status', RUNNING, state='running')
            return self._admit_step(rec, row, operation, turn, call)
        except sqlite3.Error:
            with self.monitor.lock:
                rec['failed'] = True
            return False
        except (KeyError, OSError, AttributeError, TypeError, ValueError, RuntimeError):
            return False
        finally:
            with self.monitor.lock:
                rec.pop('checking', None)

    def _admit_step(self, rec, row, operation, turn, call):
        """同一原端投递只保留一次审批上下文。途中收紧为逐次确认时仅暂停当前调用。"""
        while True:
            with self.monitor.lock:
                if not self._live(rec, time()) or rec.get('denied') or not rec.get('executing'):
                    return False
                first = self.monitor.db.execute('SELECT count(*) FROM device_calls WHERE task_id=?',
                                                (rec['task_id'],)).fetchone()[0]
            operations, required, step = self._recheck(rec, row, operation, first)
            with self.monitor.lock:
                if (not self._live(rec, time()) or rec['state'] != 'running'
                        or rec.get('denied') or not rec.get('executing')):
                    return False
                scope = _work_scope(rec, row, operation, operations)
                # 不能按拒绝的清单改写任务范围。新清单必须保留已放行的前缀及本次实际调用。
                steps = scope[-1]
                if (scope[:-1] != rec['executing'][:-1] or step >= len(steps)
                        or steps[:first] != rec['executing'][-1][:first]
                        or collaboration_guard.work_key(row, operation) != steps[step]):
                    return False
                action = self._authorize_work(rec, row, operation, operations)
                if action == 'deny':
                    rec['denied'] = True
                    return False
                if action == 'proceed':
                    return self._claim_call(rec, first, step, turn, call, scope, not required)
                if action != 'wait' or time() >= rec['deadline']:
                    rec['denied'] = True
                    return False
                # Center 已登记开始。只在本机展示待办，不回退已发送的运行进度。
                gate = Event()
                rec.update(tool_gate=gate, state='waiting_confirmation')
            if not gate.wait(max(0, rec['deadline'] - time())):
                with self.monitor.lock:
                    if rec.get('tool_gate') is gate:
                        self._resume(rec, False)

    def _resume(self, rec, allow):
        rec.update(state='running', denied=not allow)
        rec.pop('decision_id', None)
        rec.pop('requested', None)
        rec.pop('tool_gate').set()

    def _claim_call(self, rec, first, step, turn, call, scope, skipped):
        task = rec['task_id']
        with self.monitor.db as db:
            if not device_pairs.bind_turn(db, task, turn):
                return False
            inserted = db.execute("""INSERT INTO device_calls VALUES (?,?,?,?) ON CONFLICT DO NOTHING""",
                                  (task, call, step, skipped))
            if not inserted.rowcount:
                return False
            # 原端未发出调用的已满足步骤使用本机编号，和本次实际调用一起提交。
            db.executemany('INSERT INTO device_calls VALUES (?,?,?,1)',
                           ((task, uuid4().hex, index) for index in range(first, step)))
        rec['executing'] = scope
        if not skipped:
            rec['released'] = True
        return not skipped

    def _process(self, rec, row):
        try:
            state = self.runtime.state(row)
            if state == 'idle':
                if not self.link.check(rec['event']) or not _project_ok(row):
                    self._emit(rec, 'result', state='unavailable')
                    return
                # 等待 Center 复核期间，用户可能已经在原会话开始新任务。
                state = self.runtime.state(row)
            if state in ('busy', 'closed'):
                self._wait(rec, 'waiting_open' if state == 'closed' else 'queued', rec.get('summary', ''))
                return
            if state != 'idle':
                self._emit(rec, 'result', state='unavailable')
                return
            with self.monitor.lock:
                if not self._live(rec, time()):
                    return
                event = deepcopy(dict(rec['event'], clarifications=rec['clarifications']))
                if 'queries' in rec:
                    event['queries'] = deepcopy(rec['queries'])
            if 'operation' in rec:
                self._review(rec, row, rec['operation'], rec['summary'])
                return
            try:
                result = self.runtime.inspect_message(row, event)
            except ValueError as exc:
                if str(exc) not in ('busy', 'closed'):
                    raise
                self._wait(rec, 'queued' if str(exc) == 'busy' else 'waiting_open')
                return
            if not _project_ok(row):
                self._emit(rec, 'result', state='unavailable')
                return
            kind = result.get('kind')
            if kind == 'answer':
                self._emit(rec, 'result', _body(result['body']), state='completed')
            elif kind == 'question':
                self._emit(rec, 'question', _body(result['body']), ref=event['message_id'])
            elif kind == 'query':
                self._query(rec, deepcopy(result['query']))
            elif kind == 'proposal' and isinstance(result.get('operation'), dict):
                self._review(rec, row, deepcopy(result['operation']), _body(result.get('body', ''), False))
            else:
                self._emit(rec, 'result', state='unavailable')
        except (KeyError, OSError, AttributeError, TypeError, ValueError, RuntimeError, sqlite3.Error):
            try:
                if rec['state'] in ACTIVE_WORK:
                    self._emit(rec, 'result', UNKNOWN, state='unknown')
                else:
                    self._emit(rec, 'result', state='unavailable')
            except sqlite3.Error:
                # 连终态也无法落盘时，不让下一轮调度再次投递。
                with self.monitor.lock:
                    if self.records.get(rec['event']['message_id']) is rec:
                        del self.records[rec['event']['message_id']]
        finally:
            with self._idle:
                self.workers.pop(rec['key'], None)
                self._idle.notify_all()
