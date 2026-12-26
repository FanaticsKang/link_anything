"""工作台只报告本机状态。路由在独立线程复核收件权限并发送固定提示。"""
import http.client
import math
import time
import uuid

from link import mail_store as mail, mail_sync, sessions
from link.adapters import codex
from link.ported import now, read_json, write_json
from link.terminal import host_alive

RETRY = 90
HEARTBEAT = 5


def _path(store, session):
    return store.root / 'native' / 'mail' / (session['agent_id'] + '.json')


def report(store, session, busy, *, switching=False, exited=False):
    """心跳证明宿主仍在运行。忙闲只能由原生客户端确认。"""
    try:
        owner = mail.identity(store, session)
    except ValueError:
        return
    state = 'waiting'
    if not switching and not exited and type(busy) is bool:
        state = 'busy' if busy else 'idle'
    write_json(_path(store, session), dict(owner=owner, state=state, timestamp=now()))


def status(store, session, *, binding=None):
    try:
        owner = mail.identity(store, session)
        if binding and (owner['agent_id'], owner['binding_version']) != binding:
            return 'waiting'
        state = read_json(_path(store, session), {})
        if not state or not 0 <= now() - state['timestamp'] < HEARTBEAT:
            return 'waiting'
        if state.get('owner') != owner:
            return 'waiting'
        if session['terminal_id'] and not host_alive(session['terminal_id']):
            return 'waiting'
        return state['state']
    except (OSError, ValueError, KeyError, TypeError):
        return 'waiting'


def _notice(db, store, session):
    mail._scope(db, store)
    owner = mail.bound_identity(db, session['agent_id'])
    key = (owner['agent_id'], owner['binding_version'])
    db.execute('INSERT OR IGNORE INTO mail_notices(agent_id,version) VALUES(?,?)', key)
    row = db.execute('SELECT * FROM mail_notices WHERE agent_id=? AND version=?', key).fetchone()
    if not row:
        raise ValueError('Mail binding changed.')
    return row


def handover(store, session):
    with mail.transaction(store) as db:
        row = _notice(db, store, session)
        if not row['handover']:
            return None
        if mail.needs_handover(db, session['agent_id']):
            return row['handover']
        db.execute('UPDATE mail_notices SET handover=NULL WHERE agent_id=?', (row['agent_id'],))
        return None


def take(store, session, event):
    if event and event.startswith('h'):
        with mail.transaction(store) as db:
            row = _notice(db, store, session)
            if row['handover'] != event:
                raise ValueError('Invalid handover.')
            db.execute('UPDATE mail_notices SET handover=NULL WHERE agent_id=?', (row['agent_id'],))
            return []
    if not event or mail_sync.check(store, session) != event:
        raise ValueError('Invalid mail event.')
    return mail.take(store, session, event)


def watch(store, session, timeout):
    if not math.isfinite(timeout) or timeout <= 0:
        return ''
    if session['runtime'] == 'codex':
        raise ValueError('Codex uses queue notifications.')
    token = uuid.uuid4().hex
    deadline = time.monotonic() + timeout
    with mail.transaction(store) as db:
        row = _notice(db, store, session)
        if (row['listening'] or 0) > now():
            raise ValueError('Mail listener already active.')
        db.execute('UPDATE mail_notices SET watcher=?, listening=?, ready=NULL WHERE agent_id=?',
                   (token, now() + min(timeout, HEARTBEAT), row['agent_id']))
    try:
        while time.monotonic() < deadline:
            time.sleep(min(.2, max(0, deadline - time.monotonic())))
            if time.monotonic() >= deadline:
                break
            idle = status(store, session) == 'idle'
            with mail.transaction(store) as db:
                row = _notice(db, store, session)
                if row['watcher'] != token:
                    return ''
                if row['ready']:
                    if idle and row['listening'] > now():
                        db.execute('UPDATE mail_notices SET event=ready, sent=? WHERE watcher=?', (now(), token))
                        return 'ready ' + row['ready']
                    db.execute('UPDATE mail_notices SET ready=NULL WHERE watcher=?', (token,))
                if row['listening'] - now() < HEARTBEAT / 2:
                    db.execute('UPDATE mail_notices SET listening=? WHERE watcher=?',
                               (now() + min(deadline - time.monotonic(), HEARTBEAT), token))
        return ''
    finally:
        with mail.transaction(store) as db:
            db.execute('UPDATE mail_notices SET watcher=NULL, listening=0, ready=NULL WHERE watcher=?', (token,))


def _deliver(store, session):
    from link.native_cli import prefix

    queue = session['runtime'] == 'codex'
    with mail.transaction(store) as db:
        row = _notice(db, store, session)
        if not queue and ((row['listening'] or 0) <= now() or row['ready']):
            return
        binding = (row['agent_id'], row['version'])
    event = handover(store, session) or mail.event(store, session)
    if not event or (row['event'] == event and now() - row['sent'] < RETRY):
        return
    if not event.startswith('h') and mail_sync.check(store, session) != event:
        return
    if status(store, session) != 'idle':
        return
    thread_id = sessions.native_id(store, session['agent_id'])
    with mail.transaction(store) as db:
        row = _notice(db, store, session)
        if (row['agent_id'], row['version']) != binding:
            return
        if row['event'] == event and now() - row['sent'] < RETRY:
            return
        if event.startswith('h'):
            if row['handover'] != event:
                return
        elif not db.execute('SELECT 1 FROM events WHERE event_id=?', (event,)).fetchone():
            return
        if not queue and ((row['listening'] or 0) <= now() or row['ready']):
            return
        if not queue:
            db.execute('UPDATE mail_notices SET ready=? WHERE agent_id=?', (event, row['agent_id']))
            return
    # 原生身份查询和事务等待期间宿主可能已切换。队列成功后才开始重试计时。
    command = prefix(store, 'codex')
    if status(store, session, binding=binding) != 'idle':
        return
    if codex.notify(thread_id, command, event, mail=True) != 'notified':
        return
    with mail.transaction(store) as db:
        db.execute('UPDATE mail_notices SET event=?, sent=? WHERE agent_id=? AND version=?',
                   (event, now(), *binding))


def sweep(store):
    if not (store.root / 'mail.sqlite3').exists():
        return
    for session in sessions.list_sessions(store):
        if status(store, session) != 'idle':
            continue
        try:
            _deliver(store, session)
        except (ValueError, OSError, http.client.HTTPException):
            # 复核拒绝、掉线或换绑只暂停当前收件箱。
            continue
