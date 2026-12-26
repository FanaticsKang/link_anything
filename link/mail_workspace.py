"""工作台专用通讯管理。目录和积压只在用户打开列表时访问 Center。"""
import http.client

from link import mail_store as mail, mail_sync, mail_wake, sessions
from link.ported import now, valid_key

ROUTES = {'/api/mail_' + op for op in (
    'state', 'configure', 'rebind', 'directory', 'connect', 'disconnect', 'restore')}


def overview(store):
    try:
        scope = mail.context(store)
    except ValueError:
        return mail_sync.state(store)
    state = mail_sync.state(store, scope=scope)
    with mail.transaction(store) as db:
        mail._scope(db, store, scope)
        rows = db.execute('SELECT agent_id,project_id,session_id,binding_version FROM bindings '
                          'WHERE url=? AND user_id=?',
                          (scope['url'], scope['user_id']))
        bindings = [dict(row) for row in rows]
        watchers = {row[0] for row in db.execute('SELECT agent_id FROM mail_notices WHERE listening>?',
                                                (now(),))}
    agents = {s['agent_id']: s for s in sessions.list_sessions(store)}
    for row in bindings:
        session = agents.get(row['session_id'])
        row['listener'] = mail_wake.status(store, session) if session else 'waiting'
        if session and session['runtime'] != 'codex' and row['agent_id'] not in watchers:
            row['listener'] = 'waiting'
    return dict(state, **scope, bindings=bindings, online=store.router_alive())


def _card(data):
    card = data.get('card')
    if not isinstance(card, dict) or card.get('agent_id') != data['agent_id']:
        raise ValueError('请选择通讯身份')
    name = card.get('name')
    users = card.get('users', [])
    if (not isinstance(name, str) or not name.strip() or len(name) > 80 or '\x00' in name
            or card.get('visibility') not in ('private', 'protected', 'public')
            or card.get('direction') not in ('send', 'receive', 'both')
            or not isinstance(users, list) or not all(map(valid_key, users))
            or not isinstance(card.get('images', False), bool) or not isinstance(card.get('files', False), bool)):
        raise ValueError('请检查名称、收发方向、授权范围和用户 ID')
    return dict(agent_id=data['agent_id'], name=name.strip(), visibility=card['visibility'],
                direction=card['direction'], users=users if card['visibility'] == 'protected' else [],
                images=card.get('images', False), files=card.get('files', False))


def handle(store, path, data):
    if path == '/api/mail_state':
        return overview(store)
    if path != '/api/mail_directory' and data.get('confirmed') is not True:
        raise PermissionError
    scope = mail.context(store)
    if scope['instance'] != data.get('instance'):
        raise RuntimeError('通讯账号已更改，请刷新')
    aid = data['agent_id']
    if not valid_key(aid):
        raise ValueError('通讯身份无效')
    if path == '/api/mail_rebind':
        version = data.get('binding_version')
        if type(version) is not int or version < 1 or not valid_key(data.get('session_id')):
            raise ValueError('请选择目标会话')
        mail.bind(store, aid, data['session_id'], expected_version=version, instance=scope['instance'])
        return {}
    if path == '/api/mail_configure':
        card = _card(data)
        with mail.transaction(store) as db:
            current = db.execute('SELECT 1 FROM bindings WHERE agent_id=?', (aid,)).fetchone()
        if not current:
            mail.bind(store, aid, aid, expected_version=0, instance=scope['instance'])
        mail_sync.configure(store, card, instance=scope['instance'])
        return {}

    owner = dict(user_id=scope['user_id'], device_id=scope['device_id'], agent_id=aid)
    if not any(card['agent_id'] == aid for card in mail_sync.state(store, scope=scope)['agents']):
        raise ValueError('请先确认通讯设置')

    def request(op, **fields):
        try:
            return mail_sync.call(store, op, fields, scope=scope)
        except (OSError, http.client.HTTPException) as exc:
            raise ValueError('通讯离线，请稍后重试') from exc

    if path == '/api/mail_directory':
        contacts = request('contacts')['contacts']
        rows = request('connections', agent_id=aid)['connections']
        items = request('frozen')['items']
        mail.connections(store, owner, refresh=rows, scope=scope)
        return dict(contacts=contacts, connections=rows,
                    items=[item for item in items if owner in (item['sender'], item['recipient'])])
    if path == '/api/mail_connect':
        peer = data['recipient']
        result = request('connect', agent_id=aid, recipient=peer)
        mail.connections(store, owner, add=(result['connection_id'], peer), scope=scope)
        return result
    cid = data['connection_id']
    if path == '/api/mail_disconnect':
        request('disconnect', agent_id=aid, connection_id=cid)
        mail.connections(store, owner, remove=cid, scope=scope)
        return {}
    if path == '/api/mail_restore':
        return request('restore', sender=data['sender'], message_id=data['message_id'], connection_id=cid)
    raise KeyError(path)
