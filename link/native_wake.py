"""原生会话的本机收件通知。只发送固定提示，业务数据由绑定的原会话另行领取。"""
import math
import threading
import time
import uuid

from link import native_ask, sessions
from link.adapters import RUNTIMES, codex
from link.ask import valid_cap_name
from link.ported import locked, now, read_json, valid_key, write_json


RECEIVE_TIMEOUT = 90
PROCESSING_TIMEOUT = 1200
HEARTBEAT_TTL = 8


def _path(store, agent_id):
    if not valid_key(agent_id):
        raise ValueError('会话编号无效')
    return store.root / 'native' / 'listeners' / (agent_id + '.json')


def _listening(state):
    return state.get('until', 0) > now()


def status(store, agent_id) -> dict:
    session = sessions.get_session(store, agent_id)
    if not session:
        return dict(available=False, reason='会话未接入')
    state = read_json(_path(store, agent_id), {})
    runtime = session['runtime']
    if runtime == 'codex':
        available = codex.available(sessions.native_id(store, agent_id))
        reason = '可发起原线程探测' if available else '本机 Codex 或原线程编号不可用'
    else:
        available = _listening(state)
        reason = '监听中' if available else RUNTIMES[runtime].LISTENER_HINT
    if session['role'] == 'probing':
        reason = '等待恢复监听' if state.get('taken') else '等待原会话领取探测通知'
    elif session['role'] == 'serving':
        reason = '等待领取' if state.get('event') else '已通过收件探测'
    return dict(available=available, reason=state.get('reason') or reason)


def publish(store, agent_id, *, name, description, capabilities, users) -> str:
    if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 80
            or not isinstance(description, str) or len(description) > 500):
        raise ValueError('共享名称须为 1 至 80 字，说明不超过 500 字')
    if (not isinstance(capabilities, list) or not 1 <= len(capabilities) <= 20
            or not all(map(valid_cap_name, capabilities))):
        raise ValueError('请填写 1 至 20 项有效的答疑能力')
    if not isinstance(users, list) or not all(map(valid_key, users)):
        raise ValueError('授权用户编号无效')
    path = _path(store, agent_id)
    with locked(store.root / 'native'):
        session = sessions.get_session(store, agent_id)
        if not session or session['role'] != 'private':
            raise ValueError('仅私有会话可启动探测')
        if any(q['direction'] in ('local', 'outgoing') and q['caller'] == agent_id
               and q['status'] in native_ask.ACTIVE for q in native_ask.records(store)):
            raise ValueError('当前会话还有未完成的主动咨询，请在收齐回复后发布')
        listener = status(store, agent_id)
        if not listener['available']:
            raise ValueError(listener['reason'])
        revision = uuid.uuid4().hex
        state = read_json(path, {})
        state.update(revision=revision, deadline=now() + RECEIVE_TIMEOUT, reason='', taken=False)
        write_json(path, state)
        sessions.update_session(store, agent_id, name=name.strip(), description=description,
                                capabilities=capabilities, users=users, revision=revision, role='probing')
        return revision


def _withdraw(store, agent_id, reason, revision=None):
    """先阻止新领取，释放目录锁后中断在途问答，最后才允许重新发布。"""
    with locked(store.root / 'native'):
        session = sessions.get_session(store, agent_id)
        if not session or revision and session['revision'] != revision:
            return
        sessions.set_role(store, agent_id, 'retiring')
        write_json(_path(store, agent_id), {'reason': reason})
    native_ask.interrupt(store, agent_id)
    with locked(store.root / 'native'):
        session = sessions.get_session(store, agent_id)
        if session and session['role'] == 'retiring':
            sessions.update_session(store, agent_id, role='private', revision='', users=[])


def unpublish(store, agent_id):
    _withdraw(store, agent_id, '')


def watch(store, agent_id: str, timeout: float, *, once: bool = False) -> str:
    """单次等待只交付一条本机编号。连续监听由调用方在每次返回后重挂。"""
    if not math.isfinite(timeout) or timeout <= 0:
        return ''
    path = _path(store, agent_id)
    watcher = uuid.uuid4().hex
    deadline = time.monotonic() + timeout
    with locked(store.root / 'native'):
        session = sessions.get_session(store, agent_id)
        if not session or session['runtime'] == 'codex' or session['role'] == 'retiring':
            raise ValueError('This session does not use background watch.')
        state = read_json(path, {})
        if _listening(state):
            raise ValueError('A listener is already active.')
        state.update(watcher=watcher, until=now() + min(timeout, HEARTBEAT_TTL), reason='', rearming=False)
        write_json(path, state)
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return ''
            with locked(store.root / 'native'):
                state = read_json(path, {})
                if state.get('watcher') != watcher or not sessions.get_session(store, agent_id):
                    return ''
                if state.get('event') and not state.get('sent'):
                    state.update(sent=True, until=0, watcher='')
                    write_json(path, state)
                    return 'ready ' + state['event']
                if state['until'] - now() < HEARTBEAT_TTL / 2 and remaining > HEARTBEAT_TTL / 2:
                    state['until'] = now() + min(remaining, HEARTBEAT_TTL)
                    write_json(path, state)
            time.sleep(min(.25, remaining))
    finally:
        with locked(store.root / 'native'):
            state = read_json(path, {})
            if state.get('watcher') == watcher:
                state.update(watcher='', until=0)
                write_json(path, state)


def waiting_for_watch(store, session):
    if not session or session['runtime'] == 'codex':
        return False
    state = read_json(_path(store, session['agent_id']), {})
    return bool(state and not _listening(state))


def matches_question(store, agent_id, question, event):
    """领取方持有 native 锁。排队通知仅对其原始授权和问题生效。"""
    session = sessions.get_session(store, agent_id)
    state = read_json(_path(store, agent_id), {})
    if session['runtime'] != 'codex' or not state:
        return event is None
    return bool(event and state.get('event') == event and state.get('sent')
                and state.get('question') == question['ask']
                and state.get('revision') == question['revision'] and state['deadline'] > now())


def take_probe(store, agent_id, event=None) -> bool:
    """只能由已绑定的会话执行。后台任务必须再次上线，才可发布名片。"""
    with locked(store.root / 'native'):
        session = sessions.get_session(store, agent_id)
        if not session or session['role'] != 'probing':
            return False
        path = _path(store, agent_id)
        state = read_json(path, {})
        if session['runtime'] == 'codex' and (not event or event != state.get('event')):
            return False
        if (state.get('revision') != session['revision'] or not state.get('sent')
                or state['deadline'] <= now() or state.get('taken')):
            return False
        state.update(taken=True, event='', sent=False, deadline=now() + RECEIVE_TIMEOUT)
        write_json(path, state)
        if session['runtime'] == 'codex':
            sessions.set_role(store, agent_id, 'serving')
        return True


def _queue(store, agent_id, revision, event):
    from link.native_cli import prefix

    with locked(store.root / 'native'):
        state = read_json(_path(store, agent_id), {})
        if state.get('revision') != revision or state.get('event') != event:
            return
        thread_id = sessions.native_id(store, agent_id)
    if codex.notify(thread_id, prefix(store, 'codex'), event) != 'notified':
        _withdraw(store, agent_id, '原线程通知失败，请检查 Codex 队列及权限', revision)


def notify_ready(store, agent_id: str) -> str:
    """登记一个本机事件，后台监听或队列线程负责交付。重复巡检不重复通知。"""
    path = _path(store, agent_id)
    with locked(store.root / 'native'):
        session = sessions.get_session(store, agent_id)
        if not session or session['role'] not in ('probing', 'serving'):
            return 'unavailable'
        state = read_json(path, {})
        if state.get('revision') != session['revision']:
            return 'unavailable'
        if state.get('event'):
            return 'notified'
        if session['role'] == 'serving':
            question = native_ask.next_pending(store, agent_id)
            if not question:
                return 'unavailable'
            state.update(question=question['ask'], deadline=now() + RECEIVE_TIMEOUT)
        elif state.get('taken'):
            return 'unavailable'
        queue = session['runtime'] == 'codex'
        if not queue and not _listening(state):
            return 'blocked'
        event = uuid.uuid4().hex
        state.update(event=event, sent=queue)
        write_json(path, state)
    if queue:
        threading.Thread(target=_queue, args=(store, agent_id, session['revision'], event),
                         daemon=True).start()
    return 'notified'


def _inspect(store, session):
    """调用者持有 native 锁。返回失效原因、是否需要发出下一条通知。"""
    agent_id = session['agent_id']
    path = _path(store, agent_id)
    state = read_json(path, {})
    if session['role'] == 'retiring' or state.get('revision') != session['revision']:
        return '监听已中断', False
    if session['role'] == 'probing':
        if state['deadline'] <= now():
            return ('监听未恢复' if state.get('taken') else '探测未领取'), False
        if state.get('taken'):
            if _listening(state):
                sessions.set_role(store, agent_id, 'serving')
            return '', False
        return '', not state.get('event')

    # 会话也可能在路由发通知前直接领走已排队的问题，超时检查不能只依赖通知编号。
    questions = [q for q in native_ask.records(store)
                 if q['agent_id'] == agent_id and q['direction'] != 'outgoing']
    for question in questions:
        if question['status'] != 'processing':
            continue
        if now() - question.get('claimed_at', question['ts']) >= PROCESSING_TIMEOUT:
            return '领取后长时间未回复，请检查原会话', False
        return '', False
    if state.get('event'):
        question = next((q for q in questions if q['ask'] == state['question']), None)
        if question and question['status'] == 'queued':
            return ('问题未领取' if now() >= state['deadline'] else ''), False
        state.update(event='', sent=False, question='', deadline=now() + RECEIVE_TIMEOUT,
                     rearming=not _listening(state))
        write_json(path, state)
    if session['runtime'] != 'codex' and not _listening(state):
        if not state.get('rearming') or now() >= state['deadline']:
            return '监听已到期，请重新启动后台任务', False
        return '', False
    return '', True


def sweep(store):
    """Router 巡检。进程启动及等待均在队列线程中进行，不占用路由循环。"""
    for original in sessions.list_sessions(store):
        if original['role'] == 'private':
            continue
        agent_id = original['agent_id']
        with locked(store.root / 'native'):
            session = sessions.get_session(store, agent_id)
            if not session or session['role'] == 'private':
                continue
            reason, notify = _inspect(store, session)
        if reason:
            _withdraw(store, agent_id, reason, session['revision'])
        elif notify:
            notify_ready(store, agent_id)
