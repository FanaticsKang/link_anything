"""托盘在线问答。正文只在内存中，持久化配置、授权和短期去重标识。"""
from contextlib import contextmanager
import http.client
from pathlib import Path
import secrets
import threading
import time
from uuid import uuid4

from link.ported import read_json, valid_key, write_json

LIFETIME = 600
QUEUE_LIMIT = 5
ACTIVE = ('sending', 'queued', 'waiting_confirmation', 'processing')


def _id():
    return uuid4().hex


def _text(value, limit):
    return isinstance(value, str) and value.strip() and len(value) <= limit and '\0' not in value


def _finish(rec, reason):
    rec.update(status='failed', reason=reason, body='', event_id=_id())


class DesktopConsultation:
    """发送、领取和撤销共用授权锁。每次启动使用新实例。"""

    actions = {'qa_state', 'qa_configure', 'qa_bind', 'qa_decide', 'qa_remove', 'remove', 'qa_command'}

    def __init__(self, monitor, port):
        self.monitor = monitor
        self.port = port
        self.root = monitor.path.parent / 'consultation'
        self.secret = secrets.token_urlsafe(32)
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.changed = threading.Event()
        self.notify = None
        self.thread = None
        self.connected = False
        self.error = ''
        self.directory = {}
        self.known = {}
        self.calls = {}
        self.records = {}
        self.working = set()
        self.seen = read_json(self.root / 'seen.json', {})
        profile = read_json(self.root / 'profile.json', {})
        self.user = profile.get('user_id', '')
        self.bindings = profile.get('bindings', {})
        self.settings = profile.get('settings', {})
        self.connection = _id() if self.settings else ''
        if self.settings:
            # 原进程的内存队列已经消失，通知提问端终止绑定旧版本的请求。
            for binding in self.bindings.values():
                binding['revision'] = _id()
            self.settings['instance'] = _id()
            self._start()

    def _save(self):
        settings = {k: v for k, v in self.settings.items() if k != 'instance'}
        write_json(self.root / 'profile.json', dict(settings=settings, user_id=self.user, bindings=self.bindings))

    def _start(self):
        write_json(self.root / 'command.json', dict(port=self.port, token=self.secret))
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()
        self.changed.set()

    def close(self):
        with self.lock:
            if self.stop.is_set():
                return
            self.stop.set()
            self.changed.set()
            self.connected = False
            self.records.clear()
            if self.thread:
                (self.root / 'command.json').unlink(missing_ok=True)
        if self.thread:
            self.thread.join(timeout=7)

    def _row(self, key):
        with self.monitor.lock:
            row = self.monitor.rows.get(key)
            if not row:
                return None
            return {k: row.get(k) for k in ('key', 'runtime', 'home', 'sid', 'root', 'archived',
                                             'status', 'task', 'cursor')}

    def _available(self, key):
        row = self._row(key)
        if row and row['status'] == 'ready' and row['archived'] is False:
            return row

    def _configure(self, data):
        from link import peers
        if data.keys() != {'url', 'token'}:
            raise ValueError
        url = peers.validate_config(data['url'], data['token'])
        if url and url == self.settings.get('url') and data['token'] == self.settings.get('token'):
            return
        self.settings = dict(url=url, token=data['token'], instance=_id()) if url else {}
        self.connection = _id()
        self.connected = False
        self.user = self.error = ''
        self.bindings.clear()
        self.known.clear()
        self.directory.clear()
        self.records.clear()
        self._save()
        if url:
            self._start()
        else:
            (self.root / 'command.json').unlink(missing_ok=True)
            self.changed.set()

    def _invalidate(self, key):
        self.bindings.pop(key, None)
        self.known.pop(key, None)
        self.records = {k: r for k, r in self.records.items() if r['key'] != key}

    def _bind(self, data):
        from link import consult_runtime
        from link.ask import valid_cap_name
        key, role = data.get('key'), data.get('role')
        row = self._available(key)
        if not self.connected or not row or not consult_runtime.supported(row['runtime']):
            raise ValueError
        if role == 'serving':
            if data.keys() != {'key', 'role', 'name', 'description', 'users', 'capabilities'}:
                raise ValueError
            users, caps = data['users'], data['capabilities']
            if (not _text(data['name'], 80) or data['description'] != '' and not _text(data['description'], 500)
                    or not isinstance(users, list) or not users or not all(map(valid_key, users)) or self.user in users
                    or not isinstance(caps, list) or not 1 <= len(caps) <= 20 or not all(map(valid_cap_name, caps))):
                raise ValueError
        elif role != 'private' or data.keys() != {'key', 'role'}:
            raise ValueError
        self._invalidate(key)
        self.bindings[key] = dict(data, agent_id=_id(), revision=_id())
        self._save()

    def _state(self):
        from link import consult_runtime
        pending = [dict(id=k, key=r['key'], body=r['body'], status=r['status'], reason=r.get('reason', 'closed'),
                        expires_at=r['expires_at'], **{'from': r['peer']}) for k, r in self.records.items()
                   if r['incoming'] and r['status'] == 'waiting_confirmation']
        return dict(url=self.settings.get('url', ''), connected=self.connected, user_id=self.user,
                    connection=self.connection,
                    error=self.error, bindings=list(self.bindings.values()), pending=pending,
                    supported=[r for r in ('codex', 'dsh') if consult_runtime.supported(r)])

    def handle(self, action, data):
        if not isinstance(data, dict) or any(not isinstance(data[k], str) for k in ('id', 'key') if k in data):
            raise ValueError
        key = data.get('key')
        serving = action == 'qa_bind' and data.get('role') == 'serving'
        if serving:
            # 探测原端可能较慢，锁外核验，返回后再次核对发起时的账号和角色。
            from link import consult_runtime
            with self.lock:
                settings, previous = self.settings, self.bindings.get(key)
                row = self._available(key)
                if not self.connected or not row:
                    raise ValueError
            if not consult_runtime.can_serve(row):
                return dict(error='unsafe_runtime')
        with self.lock:
            if self.stop.is_set():
                raise ValueError
            if action in ('qa_bind', 'qa_configure'):
                data = data.copy()
                if data.pop('connection', None) != self.connection:
                    raise ValueError
                if action == 'qa_bind' and data.pop('previous_revision', None) != self.bindings.get(key, {}).get('revision', ''):
                    raise ValueError
            self._expire()
            if action == 'qa_state' and not data:
                return self._state()
            if action == 'qa_command':
                try:
                    return self.command(data)
                except (KeyError, ValueError, OSError) as exc:
                    return dict(error=str(exc) if isinstance(exc, ValueError) and str(exc).isidentifier() else 'invalid')
            if action == 'remove' and data.keys() == {'key'} and key not in self.bindings:
                return self.monitor.remove(key)
            if action == 'qa_remove' and data.keys() == {'key', 'revision', 'archive'}:
                if not isinstance(data['archive'], bool) or self.bindings[key]['revision'] != data['revision']:
                    raise ValueError
                row = self._row(key)
                self._invalidate(key)
                self._save()
                self.monitor.remove(key)
            elif action == 'qa_configure':
                self._configure(data)
                return {}
            elif action == 'qa_bind':
                if serving and (self.settings is not settings or self.bindings.get(key) is not previous):
                    raise ValueError
                self._bind(data)
                return {}
            elif action == 'qa_decide' and data.keys() == {'id', 'decision'}:
                rec = self.records[data['id']]
                if not rec['incoming'] or rec['status'] != 'waiting_confirmation':
                    raise ValueError
                if data['decision'] == 'reject':
                    _finish(rec, 'declined')
                elif data['decision'] == 'resume' and self.connected:
                    rec.update(resume=True, status='queued')
                elif data['decision'] != 'later':
                    raise ValueError
                return {}
            else:
                raise ValueError
        # 先永久撤销，再在锁外归档。失败也不会重新发布。
        if data['archive'] and row:
            from link import consult_runtime
            try:
                return dict(archived=bool(consult_runtime.archive(row)))
            except (ValueError, OSError, RuntimeError):
                pass
        return dict(archived=False)

    def _expire(self):
        now = time.time()
        self.calls = {k: end for k, end in self.calls.items() if end > now}
        for rid in [k for k, r in self.records.items() if r['expires_at'] <= now]:
            del self.records[rid]
        if any(exp <= now for exp in self.seen.values()):
            self.seen = {k: v for k, v in self.seen.items() if v > now}
            write_json(self.root / 'seen.json', self.seen)

    def _waiting(self, key):
        return [r for r in self.records.values() if r['incoming'] and r['key'] == key and r['status'] in ACTIVE]

    def _cards(self):
        from link.native_ask import CARD_FIELDS
        cards = []
        for key, binding in self.bindings.items():
            if binding['role'] != 'serving' or not self._row(key):
                continue
            # 记录短暂不可读时暂停收件。撤下后不能重用原授权版本。
            waiting = sum(r['status'] != 'processing' for r in self._waiting(key))
            card = {k: binding[k] for k in CARD_FIELDS}
            cards.append(dict(card, allowed_users=binding['users'],
                              availability='ready' if self._available(key) and waiting < QUEUE_LIMIT else 'busy'))
        return cards

    def command(self, data):
        """本机调用只接受已启用的唯一原生身份，不能传入任意 LA 角色。"""
        from link import consult_runtime
        from link.native_ask import _check_body
        from link.store import MAX_BODY
        matches = []
        for key, binding in self.bindings.items():
            row = self._available(key)
            if (binding['role'] == 'private' and row and row['runtime'] == data['runtime']
                    and row['sid'] == data['sid'] and Path(row['home']) == Path(data['home'])
                    and Path(data['cwd']).resolve().is_relative_to(Path(row['root']).resolve())):
                matches.append(row)
        if len(matches) != 1:
            raise ValueError('unauthorized')
        row = matches[0]
        key = row['key']
        op = data['op']
        client = data.get('client')
        if not valid_key(client) or len(client) != 32:
            raise ValueError('unauthorized')
        target = data.get('target') if op == 'ask' else data.get('id')
        if op != 'discover' and not valid_key(target):
            raise ValueError('unauthorized')
        rec = self.records.get(target) if op in ('collect', 'received') else None
        if not rec or rec.get('client') != client:
            # 首次调用对照原会话记录。之后仅同一命令可以继续等待，其余需新的原端调用。
            call = consult_runtime.invocation(row, op, '' if op == 'discover' else target)
            if not call or (key, call) in self.calls:
                raise ValueError('unauthorized')
            self.calls[key, call] = time.time() + 100
        if op in ('collect', 'received'):
            if not rec or rec['incoming'] or rec['key'] != key:
                raise ValueError('unknown_or_expired')
            rec['client'] = client
            if op == 'received':
                if rec['status'] == 'answered':
                    rec.pop('answer')
                    rec['status'] = 'collected'
                return {}
            result = dict(id=rec['id'], status=rec['status'], conversation=rec['conversation_id'])
            if rec['status'] == 'answered':
                result['answer'] = rec['answer']
            if rec['status'] == 'failed':
                result['reason'] = rec['reason']
            return result
        if not self.connected:
            raise ValueError('offline')
        known = self.known.setdefault(key, {})
        if op == 'discover':
            query = data.get('query', '').strip().casefold()
            cards = [c for c in self.directory.values() if any(query in t.casefold()
                     for t in (c['name'], c['description'], *c['capabilities']))]
            known.update({c['agent_id']: (c['owner_id'], c['revision']) for c in cards})
            return dict(agents=cards)
        if op != 'ask':
            raise ValueError
        card = self.directory.get(data['target'])
        if not card or known.get(data['target']) != (card['owner_id'], card['revision']):
            raise ValueError('discover_again')
        if card['availability'] != 'ready':
            raise ValueError('busy')
        if data['cap'] not in card['capabilities']:
            raise ValueError('unknown_capability')
        _check_body(data['body'], MAX_BODY)
        conversation = data.get('conversation')
        if conversation and not any(not r['incoming'] and r['key'] == key and r['conversation_id'] == conversation
                                    and r['agent_id'] == data['target'] and r['revision'] == card['revision']
                                    and r['peer'] == card['owner_id'] for r in self.records.values()):
            raise ValueError('invalid_conversation')
        rid = _id()
        self.records[rid] = dict(key=key, incoming=False, status='sending', id=rid, client=client,
                                 agent_id=card['agent_id'], revision=card['revision'], peer=card['owner_id'],
                                 body=data['body'], cap=data['cap'], conversation_id=conversation or _id(),
                                 reply_id=_id(), expires_at=int(time.time()) + LIFETIME)
        return dict(id=rid, status='sending', conversation=self.records[rid]['conversation_id'])

    def receive(self, message):
        from link.remote_ask import _valid
        msg = dict(message)
        expires = msg.pop('expires_at', None)
        if (type(expires) is not int or not time.time() < expires <= time.time() + LIFETIME + 5
                or not _valid(msg, self.user, desktop=True)):
            return
        sender, kind = msg['from'], msg['kind']
        if kind == 'ask':
            self._inbound(msg, expires)
            return
        for rec in self.records.values():
            if (rec['peer'] != sender or expires != rec['expires_at']
                    or any(rec[k] != msg[k] for k in ('reply_id', 'revision', 'agent_id'))
                    or rec.get('ticket', msg['ticket']) != msg['ticket']):
                continue
            if rec['incoming']:
                if kind == 'ack' and rec.get('event_id') == msg['ref'] and rec['status'] in ('answered', 'failed'):
                    rec.update(delivered=True, answer='')
                continue
            if not msg['ticket'].startswith(rec['id'] + '.') or msg.get('ref', rec['id']) != rec['id']:
                continue
            rec['ticket'] = msg['ticket']
            if rec['status'] not in ACTIVE:
                if rec.get('received') == msg['id']:
                    rec.update(ack=_id())
                return
            rec['body'] = ''
            if kind in ('answer', 'reject'):
                rec.update(received=msg['id'], ack=_id())
                if kind == 'answer':
                    rec.update(status='answered', answer=msg['body'])
                else:
                    _finish(rec, msg['reason'])
            elif kind == 'status' and rec['status'] != 'processing':
                rec['status'] = msg['status']
            elif kind == 'ack' and rec['status'] == 'sending':
                rec['status'] = 'queued'
            return

    def _inbound(self, msg, expires):
        binding = next((b for b in self.bindings.values() if b['agent_id'] == msg['agent_id']), None)
        if (not binding or binding['role'] != 'serving' or binding['revision'] != msg['revision']
                or msg['from'] not in binding['users'] or msg['cap'] not in binding['capabilities']
                or not msg['ticket'].startswith(msg['id'] + '.')):
            return
        key = binding['key']
        for rec in self.records.values():
            if rec['incoming'] and rec['id'] == msg['id'] and rec['peer'] == msg['from']:
                if rec['ticket'] == msg['ticket'] and rec['status'] != 'failed':
                    rec['ack'] = _id()
                return
        rec = dict(msg, peer=msg['from'], key=key, incoming=True, status='queued', expires_at=expires)
        stamp = '|'.join((binding['revision'], msg['from'], msg['id']))
        if stamp in self.seen:
            _finish(rec, 'interrupted')
        elif not self._available(key):
            _finish(rec, 'unavailable')
        elif sum(r['status'] != 'processing' for r in self._waiting(key)) >= QUEUE_LIMIT:
            _finish(rec, 'busy')
        else:
            self.seen[stamp] = expires
            write_json(self.root / 'seen.json', self.seen)
            rec['ack'] = _id()
        self.records[_id()] = rec

    def _messages(self):
        # 问答正文等待对端回执，状态与回执仅重试到中转接收。
        for rec in self.records.values():
            if rec['expires_at'] <= time.time():
                continue
            if not self._available(rec['key']) and not (rec['incoming'] and rec['status'] == 'failed'):
                continue
            base = {k: rec[k] for k in ('agent_id', 'revision', 'reply_id', 'expires_at')}
            base['to'] = rec['peer']
            status = rec['status']
            if status == 'sending':
                if self._visible(rec):
                    yield dict(base, kind='ask', id=rec['id'], cap=rec['cap'], body=rec['body'],
                               conversation_id=rec['conversation_id'])
                continue
            if 'ticket' not in rec:
                continue
            base['ticket'] = rec['ticket']
            if rec.get('ack'):
                ref = rec['id'] if rec['incoming'] else rec['received']
                yield dict(base, kind='ack', id=rec['ack'], ref=ref)
            if not rec['incoming'] or rec.get('delivered'):
                continue
            if status == 'answered':
                yield dict(base, kind='answer', id=rec['event_id'], body=rec['answer'])
            elif status == 'failed':
                yield dict(base, kind='reject', id=rec['event_id'], ref=rec['id'], reason=rec['reason'])
            elif status in ('waiting_confirmation', 'processing') and rec.get('event_id'):
                yield dict(base, kind='status', id=rec['event_id'], status=status)

    def _visible(self, rec):
        card = self.directory.get(rec['agent_id'])
        return (card and card['owner_id'] == rec['peer'] and card['revision'] == rec['revision']
                and rec['cap'] in card['capabilities'])

    def _schedule(self):
        for key, binding in self.bindings.items():
            if binding['role'] != 'serving' or key in self.working:
                continue
            waiting = self._waiting(key)
            if waiting and not self._available(key):
                for rec in waiting:
                    _finish(rec, 'unavailable')
                continue
            if not waiting or waiting[0]['status'] != 'queued':
                continue
            rec = waiting[0]
            if rec.get('retry_at', 0) > time.monotonic():
                continue
            self.working.add(key)
            threading.Thread(target=self._answer, args=(rec,), daemon=True).start()

    def _answer(self, rec):
        from link import consult_runtime
        from link.store import MAX_ANSWER_BODY
        key = rec['key']

        def valid():
            with self.lock:
                return (self.connected and rec['expires_at'] > time.time() and self._available(key) is not None
                        and self.bindings.get(key, {}).get('revision') == rec['revision']
                        and rec['status'] in ('queued', 'processing'))

        def started():
            with self.lock:
                if not valid():
                    raise ValueError('unavailable')
                rec.update(status='processing', event_id=_id())

        try:
            row = self._available(key)
            if not row:
                raise ValueError('unavailable')
            if row['task'] == 'running':
                raise ValueError('busy')
            state = consult_runtime.state(row)
            with self.lock:
                if not valid():
                    return
                if state == 'busy':
                    raise ValueError('busy')
                resume = rec.pop('resume', False)
                if state == 'offline' or state == 'closed' and not resume:
                    raise ValueError(state)
                if state not in ('idle', 'closed'):
                    raise ValueError('unavailable')
            body = consult_runtime.answer(row, rec['body'], resume, valid, started=started)
            with self.lock:
                if not valid() or not _text(body, MAX_ANSWER_BODY):
                    raise ValueError('unavailable')
                rec.update(status='answered', event_id=_id(), body='', answer=body)
        except Exception as exc:
            # 第三方进程错误可能含私密信息，只返回约定的原因。
            reason = str(exc) if isinstance(exc, ValueError) else 'unavailable'
            with self.lock:
                if reason == 'busy':
                    rec.update(status='queued', retry_at=time.monotonic() + 1)
                elif reason in ('closed', 'offline'):
                    rec.update(status='waiting_confirmation', reason=reason, event_id=_id())
                else:
                    _finish(rec, 'unavailable')
            if reason in ('closed', 'offline') and self.notify:
                try:
                    self.notify()
                except Exception:
                    pass
        finally:
            with self.lock:
                self.working.discard(key)

    def _confirm(self, items, results):
        if not isinstance(results, list) or len(items) != len(results):
            raise ValueError
        for msg, result in zip(items, results):
            if result['id'] != msg['id']:
                raise ValueError
            for rec in self.records.values():
                if rec['reply_id'] != msg['reply_id']:
                    continue
                if result.get('ok') is not True:
                    reason = result.get('reason', 'unavailable')
                    if msg['kind'] == 'ask' and rec['status'] == 'sending':
                        _finish(rec, reason)
                    elif reason in ('expired', 'invalid_reply'):
                        rec.update(delivered=True, answer='')
                elif msg['id'] == rec.get('ack'):
                    rec.pop('ack')
                elif msg['kind'] == 'status' and rec.get('event_id') == msg['id']:
                    rec.pop('event_id')

    def _exchange(self, settings, registered):
        from link import relaylink
        from link.remote_ask import RECONNECT_GRACE

        @contextmanager
        def guard(data):
            with self.lock:
                current = not self.stop.is_set() and settings is self.settings
                if current and 'items' in data:
                    pending = list(self._messages())
                    data['items'][:] = [m for m in data['items'] if m in pending]
                    current = bool(data['items'])
                elif current and 'desktop_qa' in data:
                    data['agents'] = self._cards()
                yield current

        if not registered:
            probe = relaylink._post(self, settings, 'poll', dict(agents=[], timeout=0), guard=guard)
            if not probe:
                return False
            if probe.get('desktop_qa') != 1:
                raise ValueError('unsupported')
            with self.lock:
                if settings is not self.settings:
                    return False
                if self.user and self.user != probe['user_id']:
                    raise ValueError('account_changed')
                if not self.user:
                    self.user = probe['user_id']
                    self._save()
            # 先记住已协商的版本。首次发布若丢失响应，重试时也不能退回旧协议。
            return True
        with self.lock:
            request = dict(agents=self._cards(), timeout=1, desktop_qa=1, expected_user_id=self.user)
        reply = relaylink._post(self, settings, 'poll', request, guard=guard)
        with self.lock:
            if settings is not self.settings or self.stop.is_set() or reply is None:
                return False
            if reply.get('desktop_qa') != 1 or self.user != reply['user_id']:
                raise ValueError('account_changed')
            self._expire()
            self.directory = {card['agent_id']: card for card in reply['agents']}
            self.connected = True
            self.error = ''
            for rec in self.records.values():
                if rec['incoming'] or rec['status'] not in ACTIVE:
                    continue
                if self._visible(rec):
                    rec.pop('missing', None)
                elif (rec['agent_id'] in self.directory
                      or time.monotonic() - rec.setdefault('missing', time.monotonic()) >= RECONNECT_GRACE):
                    _finish(rec, 'unavailable')
            for item in reply['items']:
                self.receive(item)
            self._schedule()
            pending = list(self._messages())
        for start in range(0, len(pending), relaylink.MAX_BATCH):
            batch = pending[start:start + relaylink.MAX_BATCH]
            response = relaylink._post(self, settings, 'send', dict(items=batch), guard=guard)
            if response is None:
                continue
            with self.lock:
                if settings is self.settings and response['user_id'] == self.user:
                    self._confirm(batch, response['results'])
        return True

    def _run(self):
        from link import relaylink
        active = None
        registered = False
        delay = 1
        errors = (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError)
        while True:
            self.changed.clear()
            with self.lock:
                settings = self.settings if not self.stop.is_set() else None
            if settings is not active:
                if active:
                    try:
                        relaylink._post(self, active, 'poll', dict(logout=True))
                    except errors:
                        pass
                active, registered, delay = settings, False, 1
            if settings is None:
                return
            if not settings:
                self.changed.wait()
                continue
            try:
                registered = self._exchange(settings, registered)
                delay = 1
            except errors as exc:
                with self.lock:
                    if settings is self.settings:
                        self.connected = False
                        self.directory.clear()
                        self.error = str(exc) if str(exc) in ('unsupported', 'account_changed') else 'offline'
                        self._expire()
                self.changed.wait(delay)
                delay = min(8, 2 * delay)
