"""原生定向问答。消息以方向、来源和问题号去重，领取和回执共用本机锁。"""
import hashlib
import time
import uuid

from link import peers, sessions
from link.ask import ASK_POLL, clamp_timeout, valid_cap_name
from link.ported import locked, now, read_json, valid_key, write_json
from link.store import MAX_ANSWER_BODY, MAX_BODY

SUMMARY_FIELDS = ('ask', 'id', 'agent_id', 'caller', 'cap', 'conversation_id', 'status',
                  'body', 'answer', 'ts', 'direction', 'reason', 'remote_user')
CARD_FIELDS = ('agent_id', 'name', 'capabilities', 'description', 'revision')
ACTIVE = ('sending', 'queued', 'processing')


def records(store) -> list[dict]:
    """调用方持有 native 锁。按接收时间读取，拒绝跳过损坏的领取记录。"""
    folder = store.root / 'native' / 'questions'
    return sorted((read_json(p) for p in folder.glob('*.json')), key=lambda rec: rec['ts'])


def save(store, rec) -> None:
    """调用方持有 native 锁。哈希文件名避免路径拼接和大小写碰撞。"""
    key = '\0'.join((rec['direction'], rec.get('remote_user', ''), rec['id']))
    name = hashlib.sha256(key.encode('utf-8')).hexdigest() + '.json'
    write_json(store.root / 'native' / 'questions' / name, rec)


def summary(store) -> list[dict]:
    with locked(store.root / 'native'):
        return [{k: rec[k] for k in SUMMARY_FIELDS if k in rec} for rec in records(store)]


def _private(store, caller):
    session = sessions.get_session(store, caller)
    if not session or session['role'] != 'private':
        raise ValueError('A private task session is required.')


def _listener_state(store, agent_id):
    # 仅核验旧协议中已经签发的领取凭据，避免绕过原授权。
    if not valid_key(agent_id):
        raise ValueError('会话编号无效')
    return read_json(store.root / 'native' / 'listeners' / (agent_id + '.json'), {})


def waiting_for_watch(store, session):
    if not session or session['runtime'] == 'codex':
        return False
    state = _listener_state(store, session['agent_id'])
    return bool(state and state.get('until', 0) <= now())


def _cards(store, caller):
    _private(store, caller)
    busy = {r['agent_id'] for r in records(store)
            if r['direction'] != 'outgoing' and r['status'] == 'processing'}
    cards = []
    for target in sessions.list_sessions(store):
        if target['role'] != 'serving':
            continue
        card = {k: target[k] for k in CARD_FIELDS}
        unavailable = target['agent_id'] in busy or waiting_for_watch(store, target)
        card.update(owner_id='', availability='busy' if unavailable else 'ready')
        cards.append(card)
    return cards + peers.directory(store)


def _discovery_path(store, caller):
    return store.root / 'native' / 'discovered' / (caller + '.json')


def _identity(card, state):
    binding = dict(owner_id=card['owner_id'], revision=card['revision'])
    if card['owner_id']:
        binding.update(center_url=state['url'], user_id=state['user_id'])
    return binding


def discover(store, caller: str, query: str = '') -> list[dict]:
    with locked(store.root / 'native'):
        query = query.strip().casefold()
        matches = [card for card in _cards(store, caller) if any(
            query in text.casefold() for text in (card['name'], card['description'], *card['capabilities']))]
        _remember(store, caller, matches)
        return matches


def _remember(store, caller, matches):
    if not matches:
        return
    # 仅更新本次展示过的名片。查询其他能力时保留原来选中的目标。
    path = _discovery_path(store, caller)
    known = read_json(path, {})
    state = peers.state(store) if any(card['owner_id'] for card in matches) else {}
    current = {}
    for card in matches:
        agent_id = card['agent_id']
        # 同一编号对应多张名片时不可依靠返回顺序选人。
        current[agent_id] = None if agent_id in current else _identity(card, state)
    write_json(path, known | current)


def _check_body(body, limit):
    if not isinstance(body, str) or not body.strip() or len(body) > limit:
        raise ValueError('Expected a non-empty message up to %d characters.' % limit)


def ask(store, caller, cap, body, *, to=None, conversation=None, timeout=0) -> dict:
    """每次发起一个定向问题。追问固定首轮双方、授权版本和中转账号。"""
    if not valid_cap_name(cap):
        raise ValueError('Choose one valid capability.')
    _check_body(body, MAX_BODY)
    with locked(store.root / 'native'):
        cards = _cards(store, caller)
        first = None
        if conversation is not None:
            first = next((r for r in records(store) if r['conversation_id'] == conversation
                          and r['direction'] != 'incoming' and r['caller'] == caller), None)
            if not first or to is not None and first['agent_id'] != to:
                raise ValueError('Conversation does not match the caller and target.')
            to = first['agent_id']
        choices = [c for c in cards if cap in c['capabilities']
                   and (to is None or c['agent_id'] == to)]
        if not choices:
            raise ValueError('Target or capability unavailable.')
        if len(choices) > 1:
            _remember(store, caller, choices)
            return {'status': 'ambiguous', 'candidates': choices}
        target = choices[0]
        owner = target['owner_id']
        state = peers.state(store) if owner else {}
        if first is None:
            known = read_json(_discovery_path(store, caller), {})
            agent_id = target['agent_id']
            if agent_id in known and known[agent_id] != _identity(target, state):
                raise ValueError('Target changed. Run discover again before asking.')
        if target['availability'] != 'ready' and (owner or waiting_for_watch(
                store, sessions.get_session(store, target['agent_id']))):
            raise ValueError('Target is busy.')
        rec = dict(ask=uuid.uuid4().hex, id=uuid.uuid4().hex, caller=caller, cap=cap,
                   conversation_id=conversation or uuid.uuid4().hex, agent_id=target['agent_id'],
                   revision=target['revision'], direction='local', body=body.strip(), answer='',
                   ts=now(), status='queued')
        if owner:
            if not state['connected'] or not state['user_id']:
                raise ValueError('Center disconnected.')
            rec.update(direction='outgoing', status='sending', reply_id=uuid.uuid4().hex,
                       remote_user=owner, user_id=state['user_id'], center_url=state['url'])
        if first and any(first.get(k) != rec.get(k) for k in (
                'direction', 'revision', 'remote_user', 'user_id', 'center_url')):
            raise ValueError('The original authorization is no longer available.')
        save(store, rec)
    return collect(store, caller, rec['ask'], timeout)


def _authorized(store, session, rec):
    if (not session or session['role'] != 'serving' or rec['revision'] != session['revision']
            or rec['cap'] not in session['capabilities']):
        return False
    if rec['direction'] == 'local':
        caller = sessions.get_session(store, rec['caller'])
        return caller and caller['role'] == 'private'
    state = peers.state(store)
    return (state['connected'] and state['user_id'] == rec['user_id']
            and state['url'] == rec['center_url'] and rec['remote_user'] in session['users'])


def _targeted(store, agent_id):
    return [rec for rec in records(store)
            if rec['direction'] != 'outgoing' and rec['agent_id'] == agent_id]


def next_pending(store, agent_id):
    target = sessions.get_session(store, agent_id)
    items = _targeted(store, agent_id)
    if any(rec['status'] == 'processing' for rec in items):
        return None
    return next((rec for rec in items if rec['status'] == 'queued'
                 and _authorized(store, target, rec)), None)


def pending(store, agent_id) -> bool:
    with locked(store.root / 'native'):
        return next_pending(store, agent_id) is not None


def take_one(store, agent_id: str, event=None) -> dict | None:
    with locked(store.root / 'native'):
        rec = next_pending(store, agent_id)
        if not rec:
            return None
        state = _listener_state(store, agent_id)
        if not state and event is not None:
            return None
        if state and not (event and state.get('event') == event and state.get('sent')
                          and state.get('question') == rec['ask']
                          and state.get('revision') == rec['revision'] and state.get('deadline', 0) > now()):
            return None
        # 不同远端用户可以使用相同的消息编号，给本机回答命令分配独立编号。
        claim_id = uuid.uuid4().hex if rec['direction'] == 'incoming' else rec['id']
        rec.update(status='processing', claim_id=claim_id, claimed_at=now())
        save(store, rec)
        return dict(id=claim_id, cap=rec['cap'], body=rec['body'], caller=rec['caller'],
                    conversation_id=rec['conversation_id'])


def answer(store, agent_id, question_id, body) -> dict:
    _check_body(body, MAX_ANSWER_BODY)
    with locked(store.root / 'native'):
        target = sessions.get_session(store, agent_id)
        rec = next((r for r in _targeted(store, agent_id)
                    if r['status'] == 'processing' and r.get('claim_id') == question_id), None)
        if not rec or not _authorized(store, target, rec):
            raise ValueError('Question is not claimed by this authorized session.')
        rec.update(status='answered', answer=body.strip(), reply_to=rec['id'],
                   answer_id=uuid.uuid4().hex)
        save(store, rec)
        return {'status': 'answered', 'reply_to': question_id}


def collect(store, caller, ask_id, timeout=0) -> dict:
    deadline = time.monotonic() + clamp_timeout(timeout)
    while True:
        with locked(store.root / 'native'):
            _private(store, caller)
            rec = next((r for r in records(store) if r['direction'] != 'incoming'
                        and r['caller'] == caller and r['ask'] == ask_id), None)
            if not rec:
                raise ValueError('Question not found for this caller.')
            result = {k: rec[k] for k in ('ask', 'id', 'agent_id', 'conversation_id')}
            if rec['status'] == 'answered':
                if rec.get('collected'):
                    return dict(result, status='collected')
                rec['collected'] = True
                save(store, rec)
                return dict(result, status='answered', answer=rec['answer'], reply_to=rec['id'])
            if rec['status'] not in ACTIVE:
                return dict(result, status='failed', reason=rec.get('reason', 'unavailable'))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return dict(result, status='pending')
        time.sleep(min(ASK_POLL, remaining))


def cancel_caller(store, agent_id) -> None:
    """调用方持有 native 锁。任务会话退出后不再占用提供方的领取位置。"""
    for rec in records(store):
        if rec['direction'] == 'incoming' or rec['caller'] != agent_id or rec['status'] not in ACTIVE:
            continue
        rec.update(status='failed', reason='disconnected')
        save(store, rec)


def interrupt(store, agent_id=None) -> None:
    """重启仅中断已领取问题，撤销还要中断该提供方所有未领取问题。"""
    with locked(store.root / 'native'):
        for rec in records(store):
            if rec['direction'] == 'outgoing' or rec['status'] not in ACTIVE:
                continue
            if agent_id is None and rec['status'] != 'processing':
                continue
            if agent_id is not None and rec['agent_id'] != agent_id:
                continue
            rec.update(status='failed', reason='interrupted' if agent_id is None else 'revoked')
            save(store, rec)
