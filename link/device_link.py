"""同账号设备的登录、凭据和 V3 同步。连接状态和本机配对共用监控锁。"""
from base64 import b64decode, b64encode
import ctypes
import http.client
import json
import math
import re
import secrets
import sqlite3
from threading import Lock, Thread
import time
from urllib.parse import urlsplit

from link import device_pairs
from link.ported import read_json, valid_key, write_json

IO_TIMEOUT = 5
PROBE_WAIT = .05
PROBE_TTL = 5
MAX_BODY = 4 * 1024 * 1024
ERRORS = {400: ('body_too_large', 'invalid_request', 'invalid_event', 'invalid_body', 'invalid_deadline'),
          401: ('invalid_credentials', 'device_removed'),
          404: ('not_found', 'unavailable'),
          409: ('stale_instance', 'stale_pair', 'stale_card', 'stale_message', 'busy',
                'expired', 'finished', 'event_conflict', 'not_started'),
          429: ('rate_limited',), 500: ('internal_error',)}
REQUESTS = {'logout': set(), 'devices/remove': {'device_id'}, 'pairs/remove': {'pair_id', 'revision'},
            'pairs/add': {'source', 'targets'}, 'send': {'event'}}
CARD_FIELDS = {'device_id', 'agent_id', 'runtime', 'name', 'project_label', 'short_id',
               'state', 'capabilities', 'policy', 'card_revision'}


class _Blob(ctypes.Structure):
    _fields_ = [('size', ctypes.c_uint32), ('data', ctypes.c_void_p)]


def _dpapi(data, *, protect):
    # 禁止交互，不使用本机范围标记。只能由当前 Windows 用户解封。
    if not hasattr(ctypes, 'windll'):
        raise ValueError('credentials_unavailable')
    api = ctypes.windll.crypt32
    operation = api.CryptProtectData if protect else api.CryptUnprotectData
    buffer = ctypes.create_string_buffer(data)
    source, result = _Blob(len(data), ctypes.addressof(buffer)), _Blob()
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ValueError('credentials_unavailable')
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(result.data))


def _site(url):
    try:
        url = url.strip().rstrip('/')
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except (AttributeError, TypeError, ValueError):
        raise ValueError('invalid_url') from None
    if (not host or port == 0 or parts.username is not None or parts.path or '?' in url or '#' in url
            or '\\' in url or not url.isprintable() or any(c.isspace() for c in url)
            or not (parts.scheme == 'https' or parts.scheme == 'http' and host == '127.0.0.1')):
        raise ValueError('invalid_url')
    host = f'[{host}]' if ':' in host else host
    default = 443 if parts.scheme == 'https' else 80
    return f'{parts.scheme}://{host}' + (f':{port}' if port and port != default else '')


def _object(items):
    fields = dict(items)
    if len(fields) != len(items):
        raise ValueError('invalid_response')
    return fields


def _finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError('invalid_response')
    return number


def _response(path, status, raw, data):
    try:
        reply = json.loads(raw.decode('utf-8'), object_pairs_hook=_object,
                           parse_float=_finite, parse_constant=_finite)
    except (ValueError, RecursionError):
        raise ValueError('unsupported' if path == 'info' else 'invalid_response') from None
    if path == 'info':
        if (status != 200 or reply != dict(v=3, ok=True, collaboration=1)
                or type(reply['collaboration']) is not int):
            raise ValueError('unsupported')
    if (not isinstance(reply, dict) or type(reply.get('v')) is not int or reply.pop('v') != 3
            or reply.pop('ok', None) is not (status == 200)):
        raise ValueError('invalid_response')
    if status != 200:
        if reply.keys() != {'error'} or reply['error'] not in ERRORS.get(status, ()):
            raise ValueError('invalid_response')
        if path == 'pairs/remove' and status == 404 and reply['error'] == 'unavailable':
            return dict(pair_id=data['pair_id'])
        raise ValueError(reply['error'])
    return reply


def _post(url, path, data, token, lock, guard):
    parts = urlsplit(url)
    connection = http.client.HTTPSConnection if parts.scheme == 'https' else http.client.HTTPConnection
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    try:
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError):
        raise ValueError('invalid_request') from None
    if len(raw) > MAX_BODY:
        raise ValueError('body_too_large')
    conn = connection(parts.hostname, parts.port, timeout=IO_TIMEOUT)
    try:
        # 直接连接并由系统校验证书。握手、等待响应在锁外，不跟随重定向。
        conn.connect()
        with lock:
            guard()
            conn.sock.settimeout(1)
            conn.request('POST', '/v3/' + path, raw, headers)
            conn.sock.settimeout(IO_TIMEOUT)
        response = conn.getresponse()
        body = response.read(4 * MAX_BODY + 1)
        if len(body) > 4 * MAX_BODY:
            raise ValueError('invalid_response')
        return _response(path, response.status, body, data)
    except (OSError, http.client.HTTPException, UnicodeError):
        raise ValueError('offline') from None
    finally:
        conn.close()


def _point(value):
    return (isinstance(value, dict) and value.keys() == {'device_id', 'agent_id'}
            and all(map(valid_key, value.values())))


def _pairs(values):
    return isinstance(values, list) and all(
        isinstance(p, dict) and p.keys() == {'pair_id', 'revision', 'left', 'right'}
        and valid_key(p['pair_id']) and valid_key(p['revision']) and _point(p['left']) and _point(p['right'])
        for p in values)


def _endpoints(left, right):
    return frozenset((p['device_id'], p['agent_id']) for p in (left, right))


def _selection(data, device_id):
    targets = data['targets']
    source = data['source']
    if (not isinstance(targets, list) or not targets
            or any(not isinstance(p, dict) or p.keys() != {'device_id', 'agent_id', 'card_revision'}
                   or not all(map(valid_key, p.values())) for p in [source, *targets])
            or source['device_id'] != device_id or any(p['device_id'] == device_id for p in targets)):
        raise ValueError('invalid_request')
    return {_endpoints(source, target) for target in targets}


def _directory(result, device_id, instance_id):
    if (result.keys() != {'devices', 'cards', 'pairs', 'events'} or not _pairs(result['pairs'])
            or not all(isinstance(x, list) for x in result.values())):
        raise ValueError('invalid_response')
    instances = {}
    for device in result['devices']:
        if (not isinstance(device, dict) or device.keys() != {'device_id', 'name', 'online', 'instance_id'}
                or not valid_key(device['device_id']) or device['device_id'] in instances
                or not isinstance(device['name'], str) or type(device['online']) is not bool
                or not (valid_key(device['instance_id']) if device['online'] else device['instance_id'] == '')):
            raise ValueError('invalid_response')
        instances[device['device_id']] = device['instance_id']
    if instances.get(device_id) != instance_id:
        raise ValueError('invalid_response')
    if any(point['device_id'] not in instances for pair in result['pairs']
           for point in (pair['left'], pair['right'])):
        raise ValueError('invalid_response')
    agents = set()
    for card in result['cards']:
        if (not isinstance(card, dict) or card.keys() != CARD_FIELDS
                or not all(valid_key(card[k]) for k in ('device_id', 'agent_id', 'short_id', 'card_revision'))
                or not instances.get(card['device_id']) or not isinstance(card['capabilities'], dict)
                or card['capabilities'].keys() != {'identify', 'read', 'execute'}
                or not all(type(v) is bool for v in card['capabilities'].values())
                or card['runtime'] not in ('codex', 'dsh') or card['policy'] not in ('deny', 'confirm', 'allow')
                or card['state'] not in ('idle', 'busy', 'closed', 'unavailable')
                or not all(isinstance(card[k], str) for k in ('name', 'project_label'))
                or (card['device_id'], card['agent_id']) in agents):
            raise ValueError('invalid_response')
        agents.add((card['device_id'], card['agent_id']))


class DeviceLink:
    def __init__(self, monitor):
        self.monitor = monitor
        self.probe = None
        self._probe_worker = None
        self._path = monitor.path.parent / 'collaboration' / 'credentials.json'
        self._logout_marker = self._path.with_suffix('.logout')
        self._login = Lock()
        self._poll = Lock()
        self._closed = False
        self._profiles = []
        self._profile = None
        self.generation = 0
        self._reset('')
        try:
            encoded = read_json(self._path)
            if not encoded:
                return
            self._profiles = json.loads(_dpapi(b64decode(encoded, validate=True), protect=False))
            profile = next((p for p in self._profiles if p.get('token')), None)
        except (ValueError, OSError, TypeError):
            self.error = 'credentials_unavailable'
            return
        if not profile:
            return
        # 只有确认退出标记不存在才恢复同步。无法读取时仅保留主动重试退出的身份。
        self.error = 'logout_pending'
        try:
            self._logout_marker.stat()
        except FileNotFoundError:
            self.error = ''
        except OSError:
            pass
        self._profile = profile

    @property
    def scope(self):
        profile = self._profile
        if profile and profile.get('token'):
            return profile['url'], profile['user_id'], profile['device_id']
        return None

    @property
    def online(self):
        return bool(self.scope and self._synced and time.time() < self._profile['expires_at']
                    and time.monotonic() - self._synced < 40)

    def _save(self):
        try:
            raw = json.dumps(self._profiles).encode()
            write_json(self._path, b64encode(_dpapi(raw, protect=True)).decode('ascii'))
            self._logout_marker.unlink(missing_ok=True)
        except (ValueError, OSError):
            raise ValueError('credentials_unavailable') from None

    def _reset(self, error):
        self.generation += 1
        self._directory_revision = 0
        self._observations = {}
        self.server_offset = self.clock_margin = 0
        self.instance_id = self.epoch = ''
        self.monitor.device_enabled = False
        self._synced = 0
        self._received = []
        self.cards, self.devices = [], []
        self.error = error

    def _forget(self, error, profile=None):
        """已确认移除才清除本作用域。仅令牌失效时保留安装身份和长期关系。"""
        self._reset(error)
        profile, self._profile = profile or self._profile, None
        if not profile:
            return
        token = profile.pop('token', None)
        expires = profile.pop('expires_at', None)
        if error == 'device_removed':
            if 'device_id' in profile:
                scope = profile['url'], profile['user_id'], profile['device_id']
                with self.monitor.db as db:
                    for table in ('device_revocations', 'device_bindings'):
                        db.execute(f'DELETE FROM {table} WHERE center_url=? AND user_id=? AND device_id=?', scope)
            self._profiles.remove(profile)
        try:
            self._save()
        except ValueError:
            if not error and token:
                # 保留重试所需的旧身份，禁止恢复同步。独立的空标记不含凭据。
                profile.update(token=token, expires_at=expires)
                self._profile = profile
                self.error = 'logout_pending'
                try:
                    self._logout_marker.touch()
                except OSError:
                    pass  # 整个目录不可写时仍允许本进程再次退出。
            raise

    def _current(self, generation):
        if self._closed or self.generation != generation:
            raise ValueError('stale_connection')
        if self.scope and self._profile['expires_at'] <= time.time():
            self._forget('invalid_credentials')
            raise ValueError('invalid_credentials')

    def _logout(self, generation):
        with self.monitor.lock:
            self._current(generation)
            profile = self._profile
            url, token = profile['url'], profile['token']
            session = dict(instance_id=self.instance_id, epoch=self.epoch) if self.instance_id else None
            try:
                self._forget('')
            except ValueError:
                if self.error != 'logout_pending':
                    raise
            generation = self.generation

        def guard():
            self._current(generation)

        def send(path, data):
            # 即使本机清理失败，也只用捕获的旧令牌在原站点注销，不再发布任何名片。
            result = _post(url, path, dict(data, v=3), token, self.monitor.lock, guard)
            with self.monitor.lock:
                guard()
                self._validate(path, data, result, None, profile)
            return result

        try:
            if session:
                try:
                    result = send('logout', session)
                except ValueError as exc:
                    if str(exc) != 'stale_instance':
                        raise
                    session = None
            if not session:
                opened = send('open', {})
                result = send('logout', {key: opened[key] for key in ('instance_id', 'epoch')})
        except ValueError as exc:
            with self.monitor.lock:
                guard()
                if str(exc) == 'device_removed':
                    self._forget('device_removed', profile)
                elif self.error != 'logout_pending':
                    self.error = 'logged_out_locally'
                raise ValueError(self.error) from None
        with self.monitor.lock:
            guard()
            if self.error == 'logout_pending':
                raise ValueError(self.error)
            return result

    def _call(self, generation, path, data, *, event=None):
        with self.monitor.lock:
            self._current(generation)
            profile = self._profile
            url, token = profile['url'], profile.get('token')
            req = dict(data, v=3)
            if path not in ('info', 'login', 'open'):
                req.update(instance_id=self.instance_id, epoch=self.epoch)

        def guard():
            self._current(generation)
            if path in ('send', 'check'):
                outgoing = path == 'send' or event.get('source_instance') == self.instance_id
                if not self.online or not self._match(event, outgoing):
                    raise ValueError('unavailable')
                if path == 'check' and req['start'] and outgoing == (event.get('kind') in ('message', 'supplement')):
                    raise ValueError('unavailable')
            if path == 'pairs/add':
                source = data['source']
                bindings = device_pairs.bindings(self.monitor.db, self.scope)
                if not any(row['project_verified'] and row['agent_id'] == source['agent_id']
                           and row['card_revision'] == source['card_revision'] for row in bindings.values()):
                    raise ValueError('stale_card')
            if path == 'poll' and device_pairs.pending(self.monitor.db, self.scope):
                raise ValueError('pending_revocation')

        try:
            reply = _post(url, path, req, token, self.monitor.lock, guard)
            with self.monitor.lock:
                guard()
                self._validate(path, data, reply, event, profile)
            return reply
        except ValueError as exc:
            with self.monitor.lock:
                self._current(generation)
                error = str(exc)
                if error in ('invalid_credentials', 'device_removed'):
                    self._forget(error, profile)
                elif error == 'stale_instance' and path in ('send', 'check'):
                    # 对端也可能先换了实例。下一轮 poll 单独核验本机，保留其他配对的工作。
                    self.error = error
                elif error in ('stale_instance', 'offline', 'invalid_response'):
                    self._reset(error)
            raise

    def _validate(self, path, data, reply, event, profile):
        if path == 'info':
            return
        if path == 'login':
            if (reply.keys() == {'user_id', 'device_id', 'token', 'expires_at'}
                    and type(reply['expires_at']) in (int, float) and time.time() < reply['expires_at'] < math.inf
                    and isinstance(reply['token'], str) and re.fullmatch('[0-9a-f]{64}', reply['token'])
                    and all(valid_key(reply[k]) and profile.get(k, reply[k]) == reply[k]
                            for k in ('user_id', 'device_id'))):
                return
        elif path == 'open':
            fields = {'epoch', 'instance_id'}
            stamp = reply.get('server_time')
            legacy = reply.keys() == fields and urlsplit(profile['url']).hostname == '127.0.0.1'
            timed = (reply.keys() == fields | {'server_time'} and type(stamp) in (int, float)
                     and 0 < stamp < 253402300800)
            if (timed or legacy) and all(valid_key(reply[k]) for k in fields):
                return
        elif path == 'poll':
            return _directory(reply, self.scope[2], self.instance_id)
        elif path == 'check':
            source, target = event['source_instance'], event['target_instance']
            if event['kind'] not in ('message', 'supplement'):
                source, target = target, source
            if reply == dict(valid=True, source_instance=source, target_instance=target) and reply['valid'] is True:
                return
        elif path == 'pairs/add':
            expected = _selection(data, self.scope[2])
            if (reply.keys() == {'pairs'} and _pairs(reply['pairs']) and len(reply['pairs']) == len(expected)
                    and {_endpoints(p['left'], p['right']) for p in reply['pairs']} == expected
                    and len({p['pair_id'] for p in reply['pairs']}) == len(expected)):
                return
        elif path == 'pairs/remove':
            if reply == dict(pair_id=data['pair_id']):
                return
        elif path == 'send':
            if reply == dict(event_id=event['event_id']):
                return
        elif reply == dict(device_id=data.get('device_id', profile['device_id'])):
            return
        raise ValueError('invalid_response')

    def login(self, url: str, username: str, password: str, device_name: str) -> dict:
        site = _site(url)
        if not all(isinstance(x, str) and x for x in (username, password, device_name)):
            raise ValueError('invalid_credentials')
        with self._login:
            with self.monitor.lock:
                if self._closed:
                    raise ValueError('closed')
                self._forget('')
                generation = self.generation
                profile = next((p for p in self._profiles if (p['url'], p['username']) == (site, username)), None)
                if not profile:
                    profile = dict(url=site, username=username, installation_key=secrets.token_hex(32))
                    self._profiles.append(profile)
                self._profile = profile
            self._call(generation, 'info', {})
            with self.monitor.lock:
                self._current(generation)
                # 首次提交口令前先确认本机能保护安装密钥，登录回包丢失时也能重用设备身份。
                self._save()
            data = dict(username=username, password=password, device_name=device_name,
                        installation_key=profile['installation_key'])
            result = self._call(generation, 'login', data)
            with self.monitor.lock:
                self._current(generation)
                profile.update(result)
                try:
                    self._save()
                except ValueError:
                    profile.pop('token')
                    profile.pop('expires_at')
                    self._profile = None
                    raise
            self._open(generation)
            return dict(user_id=result['user_id'], device_id=result['device_id'], expires_at=result['expires_at'])

    def _open(self, generation):
        started = time.time()
        reply = self._call(generation, 'open', {})
        with self.monitor.lock:
            self._current(generation)
            # 发送取时差下界，接收取上界。保守扣除打开实例的往返时间，不能借时差延长等待。
            if 'server_time' in reply:
                received = time.time()
                self.server_offset = reply['server_time'] - received
                self.clock_margin = max(0, received - started)
            self.instance_id, self.epoch = reply['instance_id'], reply['epoch']
            self.monitor.device_enabled = True

    def _match(self, event, outgoing=False):
        """仅认可当前双方实例及仍在监控、项目已核实的本机端点。"""
        if not isinstance(event, dict) or not valid_key(event.get('event_id')):
            return False
        edge = next((r for r in device_pairs.connections(self.monitor.db, self.scope)
                     if r['pair_id'] == event.get('pair_id') and r['revision'] == event.get('revision')), None)
        if not edge or not edge['project_verified']:
            return False
        row = self.monitor.rows.get(edge['key'])
        if (not row or row['status'] != 'ready' or row['archived'] is not False
                or row['root'] != edge['root'] or row['project'] != edge['project']):
            return False
        peer = next((d for d in self.devices if d['device_id'] == edge['peer_device_id'] and d['online']), None)
        local_side, peer_side = ('source', 'target') if outgoing else ('target', 'source')
        return (peer and event.get(local_side) == dict(device_id=self.scope[2], agent_id=edge['agent_id'])
                and event.get(peer_side) == dict(device_id=peer['device_id'], agent_id=edge['peer_agent_id'])
                and event.get(local_side + '_instance') == self.instance_id
                and event.get(peer_side + '_instance') == peer['instance_id'])

    def _revoke(self, generation, data):
        result = self._call(generation, 'pairs/remove', data)
        with self.monitor.lock:
            self._current(generation)
            with self.monitor.db as db:
                db.execute("""DELETE FROM device_revocations WHERE center_url=? AND user_id=? AND device_id=?
                           AND pair_id=? AND revision=?""", (*self.scope, data['pair_id'], data['revision']))
            self._directory_revision += 1
        return result

    def request(self, path: str, data: dict) -> dict:
        if path not in REQUESTS or not isinstance(data, dict) or data.keys() != REQUESTS[path]:
            raise ValueError('invalid_request')
        with self.monitor.lock:
            generation = self.generation
            self._current(generation)
            if not self.scope:
                raise ValueError('invalid_credentials')
            if self.error == 'logout_pending' and path != 'logout':
                raise ValueError('logout_pending')
            if path == 'pairs/remove':
                with self.monitor.db as db:
                    removed = device_pairs.disconnect(db, self.scope, **data)
                    if not removed and data not in device_pairs.pending(db, self.scope):
                        raise ValueError('stale_pair')
            if path != 'logout' and not self.online:
                raise ValueError('offline')
            if path == 'pairs/add':
                _selection(data, self.scope[2])
            elif path == 'devices/remove' and not valid_key(data['device_id']):
                raise ValueError('invalid_request')
        if path == 'logout':
            return self._logout(generation)
        if path == 'pairs/remove':
            return self._revoke(generation, data)
        result = self._call(generation, path, data, event=data.get('event'))
        if path == 'devices/remove':
            with self.monitor.lock:
                self._current(generation)
                if data['device_id'] == self.scope[2]:
                    self._forget('device_removed')
                else:
                    self._directory_revision += 1
                    with self.monitor.db as db:
                        db.execute("""DELETE FROM device_pairs WHERE peer_device_id=? AND agent_id IN
                                   (SELECT agent_id FROM device_bindings WHERE center_url=? AND user_id=? AND device_id=?)""",
                                   (data['device_id'], *self.scope))
                    self.devices = [d for d in self.devices if d['device_id'] != data['device_id']]
                    self.cards = [c for c in self.cards if c['device_id'] != data['device_id']]
        return result

    def check(self, event: dict, *, start=False) -> bool:
        try:
            with self.monitor.lock:
                generation = self.generation
                self._current(generation)
                if not self.online or not isinstance(event, dict) or not self._match(
                        event, event.get('source_instance') == self.instance_id):
                    return False
            data = {key: event[key] for key in ('pair_id', 'revision', 'message_id')}
            self._call(generation, 'check', dict(data, start=start), event=event)
            return True
        except (ValueError, KeyError, sqlite3.Error):
            return False

    def _observe(self, generation, probe, rows, unbound):
        for key, row in rows.items():
            started = time.monotonic()
            verified = False
            try:
                # 登录后首轮目录可能早于监控线程的下次核验。只为尚未绑定的项目补验一次。
                verified = key in unbound and device_pairs.project_ok(row)
                seen = probe(dict(row)) if probe else None
            except (ValueError, OSError, RuntimeError):
                seen = None
            with self.monitor.lock:
                if generation != self.generation or probe != self.probe:
                    return
                self._observations[key] = row, seen, started, verified

    def _publication(self, generation):
        # 慢探测最多占用一个后台线程。超时用暂不可用的名片维持轮询和撤销。
        with self.monitor.lock:
            self._current(generation)
            worker = self._probe_worker
            unbound = self.monitor.rows.keys() - {r[0] for r in self.monitor.db.execute('SELECT key FROM device_bindings')}
            if not worker or not worker.is_alive():
                rows = {k: dict(row) for k, row in self.monitor.rows.items() if row['status'] == 'ready'
                        and row['archived'] is False and row['runtime'] in ('codex', 'dsh')}
                if rows and (self.probe or unbound):
                    worker = self._probe_worker = Thread(
                        target=self._observe, args=(generation, self.probe, rows, unbound), daemon=True)
                    worker.start()
        if worker:
            worker.join(PROBE_WAIT)
        with self.monitor.lock:
            self._current(generation)
            current, verified = {}, []
            now = time.monotonic()
            self._observations = {k: value for k, value in self._observations.items()
                                  if self.monitor.rows.get(k) == value[0] and now - value[2] < PROBE_TTL}
            for key, row in self.monitor.rows.items():
                observed = self._observations.get(key)
                if observed and observed[3] and key in unbound:
                    verified.append((key,))
                seen = observed[1] if observed and self.probe else None
                current[key] = (dict(row, state=seen.get('state'), capabilities=seen.get('capabilities', {}))
                                if seen else row)
            with self.monitor.db as db:
                db.executemany('INSERT OR IGNORE INTO device_verified_projects VALUES (?)', verified)
                cards = device_pairs.cards(db, self.scope, current)
                pending = device_pairs.pending(db, self.scope)
                # L3 已在同一数据库去重接收后才允许确认，不能仅凭上轮取件就删除服务端事件。
                acks = [eid for agent, pair, eid in self._received if db.execute(
                    'SELECT 1 FROM device_seen WHERE agent_id=? AND pair_id=? AND event_id=? AND incoming=1',
                    (agent, pair, eid)).fetchone()]
        return cards, pending, acks

    def sync_once(self) -> list[dict]:
        with self._poll:
            with self.monitor.lock:
                if self._closed or self._login.locked() or not self.scope or self.error == 'logout_pending':
                    return []
                generation, opened = self.generation, bool(self.instance_id)
            try:
                if not opened:
                    self._open(generation)
                cards, pending, acks = self._publication(generation)
                for data in pending:
                    self._revoke(generation, data)
                with self.monitor.lock:
                    revision = self._directory_revision
                result = self._call(generation, 'poll', dict(cards=cards, timeout=1, acks=acks))
                with self.monitor.lock:
                    self._current(generation)
                    # 单条撤销只使在途目录失效，其余配对仍可使用原实例。
                    if revision != self._directory_revision:
                        return []
                    with self.monitor.db as db:
                        device_pairs.sync(db, self.scope, result['pairs'])
                    self.devices, self.cards = result['devices'], result['cards']
                    events = [e for e in result['events'] if self._match(e)]
                    self._received = [(e['target']['agent_id'], e['pair_id'], e['event_id']) for e in events]
                    self._synced, self.error = time.monotonic(), ''
                    return events
            except (ValueError, sqlite3.Error) as exc:
                with self.monitor.lock:
                    if generation == self.generation and str(exc) != 'pending_revocation':
                        self._reset(str(exc) if isinstance(exc, ValueError) else 'storage_error')
                return []

    def close(self) -> None:
        with self.monitor.lock:
            self._closed = True
            self._reset('')
            self._profile = None
