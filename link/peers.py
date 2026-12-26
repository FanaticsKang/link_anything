"""跨员工问答的本机配置、授权目录快照和最小共享名片。"""
import re
import uuid
from urllib.parse import urlsplit

from link import sessions
from link.ported import locked, now, read_json, valid_key, write_json


def config(store):
    """凭据只供中转线程读取。状态和目录不返回凭据。"""
    return read_json(store.root / 'center.json', {})


def configure(store, url, token):
    if not isinstance(url, str) or not isinstance(token, str):
        raise ValueError('请填写中转地址和凭据')
    url = url.strip().rstrip('/')
    if url:
        parts = urlsplit(url)
        local = parts.scheme == 'http' and parts.hostname == '127.0.0.1'
        if (not parts.hostname or (parts.scheme != 'https' and not local)
                or parts.username is not None or parts.path or parts.query or parts.fragment
                or parts.port == 0 or '\\' in url or any(c.isspace() for c in url)):
            raise ValueError('中转地址需为 HTTPS，只有 127.0.0.1 可使用 HTTP')
        if not re.fullmatch(r'[!-~]{32,256}', token):
            raise ValueError('中转凭据格式错误')
    with locked(store.root / 'native'):
        prior = config(store)
        if url and prior.get('url') == url and prior.get('token') == token:
            return
        if prior:
            from link import native_ask

            for record in native_ask.records(store):
                if record['direction'] != 'local' and record['status'] in native_ask.ACTIVE:
                    record.update(status='failed', reason='account_changed')
                    native_ask.save(store, record)
            # 账号或中转地址改变时，旧账号授予的跨人访问权限不能自动迁移。
            for session in sessions.list_sessions(store):
                if session['users']:
                    sessions.update_session(store, session['agent_id'], users=[])
        settings = dict(url=url, token=token, instance=uuid.uuid4().hex) if url else {}
        if (store.root / 'mail.sqlite3').exists():
            from link import mail_store

            with mail_store.transaction(store) as db:
                db.execute('UPDATE installation SET instance=NULL, url=NULL, user_id=NULL')
        write_json(store.root / 'center_state.json', {})
        write_json(store.root / 'center.json', settings)


def update(store, settings, user_id='', agents=None, error=''):
    """旧连接晚到的响应不能覆盖新配置。读者只看一份原子快照。"""
    with locked(store.root / 'native'):
        if not settings or settings != config(store):
            return
        write_json(store.root / 'center_state.json',
                   dict(instance=settings['instance'], user_id=user_id, error=error,
                        agents=agents or [], ts=now()))


def _snapshot(store):
    settings = config(store)
    current = read_json(store.root / 'center_state.json', {})
    if not settings or current.get('instance') != settings['instance']:
        current = {}
    connected = bool(current.get('user_id') and 0 <= now() - current['ts'] < 15)
    return dict(url=settings.get('url', ''), user_id=current.get('user_id', ''),
                connected=connected, error=current.get('error', '')), current.get('agents', [])


def state(store):
    return _snapshot(store)[0]


def directory(store):
    info, agents = _snapshot(store)
    return agents if info['connected'] else []


def card(store, user):
    from link import native_ask

    serving = [s for s in sessions.list_sessions(store)
               if s['role'] == 'serving' and s['revision'] and s['users'] and s['capabilities']]
    if not serving:
        return []
    busy = {r['agent_id'] for r in native_ask.summary(store)
            if r['direction'] != 'outgoing' and r['status'] == 'processing'}
    result = []
    for session in serving:
        users = [u for u in session['users'] if valid_key(u)]
        if not users:
            continue
        fields = {key: session[key] for key in native_ask.CARD_FIELDS}
        unavailable = session['agent_id'] in busy or native_ask.waiting_for_watch(store, session)
        fields.update(allowed_users=users, availability='busy' if unavailable else 'ready')
        result.append(fields)
    return result


def publish(store, agent_id: str, allowed_users: list[str]) -> str:
    """沿用已有名片发起监听验证，验证成功前不会出现在目录中。"""
    from link import native_wake

    session = sessions.get_session(store, agent_id)
    if not session:
        raise ValueError('未找到待发布的会话')
    return native_wake.publish(store, agent_id, users=allowed_users, name=session['name'],
                               capabilities=session['capabilities'], description=session['description'])


def unpublish(store, agent_id: str) -> None:
    from link import native_wake

    native_wake.unpublish(store, agent_id)
