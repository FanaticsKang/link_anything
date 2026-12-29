"""原生 CLI 的本机绑定。口令摘要与会话一次原子落盘，不进入旧注册表或同步队列。"""
import hashlib
import re
import secrets
import socket
import uuid
from pathlib import Path

from link.ported import locked, now, read_json, valid_key, write_json

JOIN_TTL = 300
ROLES = ('private', 'probing', 'serving', 'retiring')
PROFILE_FIELDS = {'name', 'description', 'users', 'capabilities', 'revision', 'role'}


SESSION_ENV = {'codex': 'CODEX_THREAD_ID', 'claude': 'CLAUDE_CODE_SESSION_ID', 'dsh': 'DSH_SESSION_ID'}


def _state(store):
    return read_json(store.root / 'cli_sessions.json', {'tickets': {}, 'agents': {}})


def _project_root(store, project_id):
    project = read_json(store.root / 'cli_projects.json', {}).get(project_id)
    if not project or project.get('project_id') != project_id:
        raise ValueError('Unknown project.')
    root = Path(project['root'])
    if not root.is_absolute() or not root.is_dir():
        raise ValueError('Project directory unavailable.')
    return root.resolve()


def _digest(ticket):
    return hashlib.sha256(ticket.encode('utf-8')).hexdigest()


def issue_join(store, project_id: str, runtime: str, terminal_id: str | None = None) -> str:
    """签发仅在本机、指定目录和运行时生效的一次口令。"""
    if runtime not in SESSION_ENV or (terminal_id is not None and not valid_key(terminal_id)):
        raise ValueError('Invalid runtime or terminal.')
    root = _project_root(store, project_id)
    ticket = secrets.token_hex(24)
    with locked(store.root / 'cli_sessions'):
        state = _state(store)
        ts = now()
        state['tickets'] = {k: v for k, v in state['tickets'].items() if v['expires'] > ts}
        state['tickets'][_digest(ticket)] = {
            'machine': socket.gethostname(), 'project_id': project_id, 'root': str(root),
            'runtime': runtime, 'terminal_id': terminal_id, 'expires': ts + JOIN_TTL,
        }
        write_json(store.root / 'cli_sessions.json', state)
    return ticket


def _local(state):
    machine = socket.gethostname()
    return [r for r in state['agents'].values() if r['machine'] == machine]


def _agent(state, agent_id):
    rec = state['agents'].get(agent_id)
    if not rec or rec['machine'] != socket.gethostname():
        raise ValueError('Session not found.')
    return rec


def _public(rec):
    """仅本机 UI 和路由使用。原生 ID 只经 native_id 供本机通知读取。"""
    return {k: v for k, v in rec.items() if k not in ('native_id', 'machine')}


def _identities(env):
    return {rt: env[key] for rt, key in SESSION_ENV.items() if env.get(key)}


def _matches(records, ids, terminal_id):
    return [r for r in records if ids.get(r['runtime']) == r['native_id']
            and r['terminal_id'] == terminal_id]


def join_session(store, ticket: str, env: dict, cwd: Path) -> dict:
    """首次接入拒绝歧义。重复接入只允许定位原来的唯一绑定，不改角色或终端。"""
    with locked(store.root / 'cli_sessions'):
        state = _state(store)
        request = state['tickets'].pop(_digest(ticket), None)
        if not request or request['expires'] <= now() or request['machine'] != socket.gethostname():
            raise ValueError('Invalid or expired join ticket.')
        project_id, runtime = request['project_id'], request['runtime']
        root = _project_root(store, project_id)
        if root != Path(request['root']) or cwd.resolve() != root:
            raise ValueError('Join from the selected project directory.')
        terminal_id = env.get('LINK_TERMINAL_ID') or None
        ids = _identities(env)
        if terminal_id != request['terminal_id'] or not valid_key(ids.get(runtime)):
            raise ValueError('Wrong terminal or runtime identity.')
        records = _local(state)
        matches = _matches(records, ids, terminal_id)
        if len(matches) == 1:
            rec = matches[0]
            if rec['project_id'] != project_id or rec['runtime'] != runtime:
                raise ValueError('Session already bound elsewhere.')
        else:
            if matches or len(ids) != 1:
                raise ValueError('Ambiguous session identity.')
            for existing in records:
                if (existing['runtime'] == runtime and existing['native_id'] == ids[runtime]
                        or terminal_id and existing['terminal_id'] == terminal_id):
                    raise ValueError('Terminal or session already bound.')
            agent_id = uuid.uuid4().hex
            rec = {
                'agent_id': agent_id, 'machine': request['machine'], 'project_id': project_id,
                'native_id': ids[runtime], 'terminal_id': terminal_id, 'runtime': runtime,
                'name': runtime + '-' + agent_id[:8], 'role': 'private', 'revision': '',
                'description': '', 'users': [], 'capabilities': [],
            }
            state['agents'][agent_id] = rec
        write_json(store.root / 'cli_sessions.json', state)
        return _public(rec)


def session_for(store, env: dict) -> dict | None:
    ids = _identities(env)
    if not ids:
        return None
    records = _matches(_local(_state(store)), ids, env.get('LINK_TERMINAL_ID') or None)
    return _public(records[0]) if len(records) == 1 else None


def get_session(store, agent_id: str) -> dict | None:
    rec = _state(store)['agents'].get(agent_id)
    if not rec or rec['machine'] != socket.gethostname():
        return None
    return _public(rec)


def list_sessions(store) -> list[dict]:
    return [_public(r) for r in _local(_state(store))]


def native_id(store, agent_id: str) -> str:
    return _agent(_state(store), agent_id)['native_id']


def update_session(store, agent_id: str, **fields) -> dict:
    """仅管理端调用。更新名片和角色时禁止改写绑定本身。"""
    if fields.keys() - PROFILE_FIELDS or fields.get('role', 'private') not in ROLES:
        raise ValueError('Invalid session field or role.')
    for key in ('users', 'capabilities'):
        items = fields.get(key, [])
        if not isinstance(items, list) or any(not isinstance(i, str) or not i.strip() for i in items):
            raise ValueError('Expected a list of non-empty strings.')
    for key in ('name', 'description', 'revision'):
        if not isinstance(fields.get(key, ''), str):
            raise ValueError('Expected text.')
    if fields.get('revision') and not re.fullmatch('[0-9a-f]{32}', fields['revision']):
        raise ValueError('Invalid revision.')
    with locked(store.root / 'cli_sessions'):
        state = _state(store)
        rec = _agent(state, agent_id)
        rec.update(fields)
        write_json(store.root / 'cli_sessions.json', state)
        return _public(rec)


def set_role(store, agent_id: str, role: str) -> None:
    update_session(store, agent_id, role=role)


def leave_session(store, agent_id: str) -> None:
    from link import mail_store, native_ask

    with locked(store.root / 'native'), locked(store.root / 'cli_sessions'):
        state = _state(store)
        if _agent(state, agent_id)['role'] != 'private':
            raise ValueError('Stop sharing before leaving.')
        native_ask.cancel_caller(store, agent_id)
        mail_store.revoke_session(store, agent_id)
        del state['agents'][agent_id]
        write_json(store.root / 'cli_sessions.json', state)
