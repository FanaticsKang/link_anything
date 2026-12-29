"""跨用户问答仅走结构化记录，发送、领取和撤权共用 native 锁。"""
import uuid

from link import native_ask, peers, sessions
from link.ported import locked, now, valid_key
from link.store import MAX_ANSWER_BODY, MAX_BODY

COMMON = {'id', 'kind', 'from', 'to', 'agent_id', 'revision', 'reply_id', 'ticket'}
EXTRA = {'ask': {'body', 'cap', 'conversation_id'}, 'answer': {'body'}, 'ack': {'ref'},
         'status': {'status'}, 'reject': {'ref', 'reason'}}
RECONNECT_GRACE = 10


def _valid(item, user, *, desktop=False):
    if not isinstance(item, dict) or not isinstance(item.get('kind'), str):
        return False
    kind = item['kind']
    if kind not in EXTRA or item.keys() != COMMON | EXTRA[kind] or item['to'] != user:
        return False
    if any(not isinstance(v, str) or not v.strip() or '\0' in v for v in item.values()):
        return False
    if not all(valid_key(item[k]) for k in item.keys() - {'ticket', 'body', 'cap'}):
        return False
    if kind == 'status' and item['status'] != 'processing' and not (
            desktop and item['status'] == 'waiting_confirmation'):
        return False
    return len(item.get('body', '')) <= (MAX_BODY if kind == 'ask' else MAX_ANSWER_BODY)


def _same_account(rec, state):
    return rec.get('user_id') == state['user_id'] and rec.get('center_url') == state['url']


def _serving(store, record):
    agent = sessions.get_session(store, record['agent_id'])
    return (agent and agent['role'] == 'serving' and agent['revision'] == record['revision']
            and record['remote_user'] in agent['users'] and record['cap'] in agent['capabilities'])


def _receive_ask(store, state, item, records):
    if not item['ticket'].startswith(item['id'] + '.'):
        return
    sender = item['from']
    rec = next((r for r in records if r['direction'] == 'incoming'
                and r['remote_user'] == sender and r['id'] == item['id']), None)
    fields = {k: item[k] for k in ('id', 'agent_id', 'revision', 'cap', 'body',
                                   'conversation_id', 'reply_id', 'ticket')}
    if rec is None:
        rec = dict(fields, direction='incoming', remote_user=sender, caller=sender, ask=uuid.uuid4().hex,
                   user_id=state['user_id'], center_url=state['url'], ts=now(), status='queued', answer='')
        if not _serving(store, rec) or native_ask.waiting_for_watch(
                store, sessions.get_session(store, rec['agent_id'])):
            return
        records.append(rec)
    elif (not _same_account(rec, state) or not _serving(store, rec)
          or any(rec[k] != v for k, v in fields.items())):
        return
    # 首次收件和回执丢失后的重投走同一条落盘路径，绝不重置已领取状态。
    rec['ack_id'] = uuid.uuid4().hex
    native_ask.save(store, rec)


def _receive_reply(store, state, item, records, directory):
    for rec in records:
        if (not _same_account(rec, state) or rec.get('remote_user') != item['from']
                or any(rec[k] != item[k] for k in ('agent_id', 'revision', 'reply_id'))):
            continue
        kind = item['kind']
        if rec['direction'] == 'incoming':
            expected = rec['ask'] if rec['status'] == 'failed' else rec.get('answer_id')
            if kind == 'ack' and expected == item['ref'] and rec['ticket'] == item['ticket']:
                rec['delivered'] = True
                native_ask.save(store, rec)
                return
            continue
        if (not item['ticket'].startswith(rec['id'] + '.') or rec.get('ticket', item['ticket']) != item['ticket']
                or item.get('ref', rec['id']) != rec['id']):
            continue
        if rec['status'] not in native_ask.ACTIVE:
            repeated = (kind == 'answer' and rec.get('answer_id') == item['id'] and rec['answer'] == item['body']
                        or kind == 'reject' and rec.get('reject_id') == item['id']
                        and rec['reason'] == item['reason'])
            if repeated and rec.get('ticket') == item['ticket']:
                rec['ack_id'] = uuid.uuid4().hex
                native_ask.save(store, rec)
            return
        caller = sessions.get_session(store, rec['caller'])
        if not caller or caller['role'] != 'private' or not _visible(rec, directory):
            return
        rec['ticket'] = item['ticket']
        if kind == 'answer':
            rec.update(status='answered', answer=item['body'], answer_id=item['id'], reply_to=rec['id'],
                       ack_id=uuid.uuid4().hex)
        elif kind == 'reject':
            rec.update(status='failed', reason=item['reason'], reject_id=item['id'], ack_id=uuid.uuid4().hex)
        elif kind == 'status':
            rec['status'] = 'processing'
        elif kind == 'ack' and rec['status'] == 'sending':
            rec['status'] = 'queued'
        native_ask.save(store, rec)
        return


def receive(store, items):
    if not items:
        return
    with locked(store.root / 'native'):
        state = peers.state(store)
        if not state['connected']:
            return
        records = native_ask.records(store)
        directory = peers.directory(store)
        for item in items:
            if not _valid(item, state['user_id']):
                continue
            if item['kind'] == 'ask':
                _receive_ask(store, state, item, records)
            else:
                _receive_reply(store, state, item, records, directory)


def _visible(rec, directory):
    return any(c['agent_id'] == rec['agent_id'] and c['owner_id'] == rec['remote_user']
               and c['revision'] == rec['revision'] and rec['cap'] in c['capabilities'] for c in directory)


def _outgoing(store, rec, directory):
    """断线重连时等待对方重新发布。明确换版或本机会话退出则立即结案。"""
    caller = sessions.get_session(store, rec['caller'])
    if caller and caller['role'] == 'private':
        if _visible(rec, directory):
            if rec.pop('missing_since', None) is not None:
                native_ask.save(store, rec)
            return True
        if not any(c['agent_id'] == rec['agent_id'] for c in directory):
            if 'missing_since' not in rec:
                rec['missing_since'] = now()
                native_ask.save(store, rec)
            if now() - rec['missing_since'] < RECONNECT_GRACE:
                return False
    if rec['status'] in native_ask.ACTIVE:
        rec.update(status='failed', reason='unavailable')
        native_ask.save(store, rec)
    return False


def _messages(store, rec, directory):
    incoming = rec['direction'] == 'incoming'
    if not rec.get('ack_id') and (rec.get('delivered')
                                  or not incoming and rec['status'] not in native_ask.ACTIVE):
        return
    if incoming:
        if not _serving(store, rec):
            return
    # 已持久化回件的确认与提问者是否仍在线无关，重发确认不再交付正文。
    elif rec['status'] in native_ask.ACTIVE and not _outgoing(store, rec, directory):
        return
    base = dict(to=rec['remote_user'], agent_id=rec['agent_id'],
                revision=rec['revision'], reply_id=rec['reply_id'])
    if not incoming and rec['status'] == 'sending':
        yield dict(base, id=rec['id'], kind='ask', cap=rec['cap'], body=rec['body'],
                   conversation_id=rec['conversation_id'])
        return
    if 'ticket' not in rec:
        return
    base['ticket'] = rec['ticket']
    if rec.get('ack_id'):
        ref = rec['id'] if incoming else rec.get('reject_id') or rec['answer_id']
        yield dict(base, id=rec['ack_id'], kind='ack', ref=ref)
    if not incoming:
        return
    if rec['status'] == 'answered' and not rec.get('delivered'):
        yield dict(base, id=rec['answer_id'], kind='answer', body=rec['answer'])
    elif rec['status'] == 'processing' and not rec.get('reported'):
        yield dict(base, id=rec['ask'], kind='status', status='processing')
    elif rec['status'] == 'failed':
        yield dict(base, id=rec['ask'], kind='reject', ref=rec['id'], reason=rec['reason'])


def pending(store):
    """持久化记录同时充当待发队列，只有对端落盘回执才结束问答重传。"""
    with locked(store.root / 'native'):
        return recheck(store)


def recheck(store, batch=None):
    """调用方持有 native 锁。连接建立后再检查一次，禁止发送已撤销的批次。"""
    state = peers.state(store)
    if not state['connected']:
        return []
    directory = peers.directory(store)
    current = [msg for rec in native_ask.records(store) if _same_account(rec, state)
               for msg in _messages(store, rec, directory)]
    if batch is None:
        return current
    return [msg for msg in batch if msg in current]


def confirm(store, accepted):
    """Center 只确认控制消息。问题和答案继续等对端回执。"""
    controls = {i['id']: i['kind'] for i in accepted if i['kind'] in ('ack', 'status')}
    if not controls:
        return
    with locked(store.root / 'native'):
        for rec in native_ask.records(store):
            changed = False
            if controls.get(rec.get('ack_id')) == 'ack':
                del rec['ack_id']
                changed = True
            if controls.get(rec['ask']) == 'status':
                rec['reported'] = True
                changed = True
            if changed:
                native_ask.save(store, rec)
