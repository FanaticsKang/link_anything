"""独立通讯注册、收发及领取前复核。"""
import http.client
import json
import sqlite3

from link import mail_files, mail_store as mail, peers, relaylink

Rejected = relaylink.MailError


def _request(store, settings, scope, op, data):
    if not settings or settings['instance'] != scope['instance'] or settings != peers.config(store):
        raise ValueError('Mail account changed.')
    payload = relaylink._post(store, settings, 'mail/' + op,
                              dict(data, device_id=scope['device_id'], instance=settings['instance'], v=2))
    if settings != peers.config(store) or ('user_id' in scope and payload['user_id'] != scope['user_id']):
        raise ValueError('Mail account changed.')
    return payload


def call(store, op, data, *, scope=None):
    """按已登记账号发起一次独立请求。"""
    return _request(store, peers.config(store), scope or mail.context(store), op, data)


def _publication(db, scope):
    key = (scope['url'], scope['user_id'])
    db.execute('INSERT OR IGNORE INTO publication(url,user_id) VALUES(?,?)', key)
    row = db.execute('SELECT agents,version,published,error FROM publication WHERE url=? AND user_id=?', key)
    result = dict(row.fetchone())
    result['agents'] = json.loads(result['agents'])
    return result


def state(store, *, scope=None):
    with mail.transaction(store) as db:
        if scope is not None:
            return _publication(db, mail._scope(db, store, scope))
        settings = peers.config(store)
        if not settings:
            return dict(agents=[], version=0, published=0, error='disabled')
        if db.execute('SELECT instance FROM installation').fetchone()[0] != settings['instance']:
            error = db.execute('SELECT error FROM registration WHERE instance=?', (settings['instance'],)).fetchone()
            return dict(agents=[], version=0, published=0, error=error[0] if error else 'offline')
        return _publication(db, mail._scope(db, store))


def configure(store, card, *, instance=None):
    """单张名片替换，仅传地址键时撤下。"""
    aid = card['agent_id']
    with mail.transaction(store) as db:
        scope = mail._scope(db, store)
        if instance is not None and scope['instance'] != instance:
            raise RuntimeError('通讯账号已更改，请刷新')
        if not db.execute('SELECT 1 FROM bindings WHERE url=? AND user_id=? AND agent_id=?',
                          (scope['url'], scope['user_id'], aid)).fetchone():
            raise ValueError('Unknown mail identity.')
        current = _publication(db, scope)
        cards = [agent for agent in current['agents'] if agent['agent_id'] != aid]
        if len(card) > 1:
            cards.append({key: card[key] for key in (
                'agent_id', 'name', 'visibility', 'direction', 'images', 'files', 'users') if key in card})
        db.execute('UPDATE publication SET agents=?,version=version+1 WHERE url=? AND user_id=?',
                   (json.dumps(cards), scope['url'], scope['user_id']))


def publish(store, settings=None):
    """首次注册仅识别账号，按账号取出本机已确认的名片。"""
    if settings is None:
        settings = peers.config(store)
    if not settings:
        raise ValueError('Mail disabled.')
    initial = dict(device_id=mail.device_id(store), instance=settings['instance'])
    try:
        reply = _request(store, settings, initial, 'register', {})
        mail.account(store, settings, reply['user_id'])
        scope = mail.context(store)
        if scope['instance'] != settings['instance']:
            raise ValueError('Mail account changed.')
        with mail.transaction(store) as db:
            mail._scope(db, store, scope)
            current = _publication(db, scope)
        if current['version'] and current['version'] != reply['version']:
            reply = _request(store, settings, scope, 'register',
                             dict(version=current['version'], agents=current['agents']))
        with mail.transaction(store) as db:
            mail._scope(db, store, scope)
            db.execute("UPDATE publication SET published=max(published,?),error='' WHERE url=? AND user_id=?",
                       (reply['version'], scope['url'], scope['user_id']))
        return scope
    except (OSError, http.client.HTTPException, ValueError) as exc:
        if settings == peers.config(store):
            error = str(exc) if isinstance(exc, Rejected) else 'offline'
            with mail.transaction(store) as db:
                db.execute('INSERT OR REPLACE INTO registration VALUES(1,?,?)', (settings['instance'], error))
                db.execute('UPDATE publication SET error=? WHERE (url,user_id) IN (SELECT url,user_id '
                           'FROM installation WHERE instance=?)', (error, settings['instance']))
        raise


def _send(store, scope, item, request):
    data = {k: item[k] for k in ('recipient', 'connection_id', 'message_id', 'conversation_id',
                                 'kind', 'body', 'created_at')}
    data.update(agent_id=item['sender']['agent_id'], reply_to=item.get('reply_to'), attachments=[])
    try:
        for attachment in item['attachments']:
            descriptor = mail_files.upload(store, item, attachment, request)
            if descriptor['media'] != attachment['media']:
                raise Rejected('media_mismatch')
            data['attachments'].append(descriptor)
        result = request('send', data)
    except Rejected as exc:
        if str(exc) in ('unsupported', 'instance_conflict', 'unregistered', 'queue_full'):
            raise
        mail.mark(store, scope, item, 'rejected', str(exc))
        return
    if result['message_id'] != item['message_id'] or result['status'] != 'stored':
        raise ValueError('Invalid receipt.')
    mail.mark(store, scope, item, 'stored')


def _receipt(store, scope, item, request, op='check'):
    data = dict(sender=item['sender'], message_id=item['message_id'])
    result = request(op, data)
    if result['status'] == 'stored' and op == 'check':
        mail_files.download(store, item, request)
        result = request('ack', data)
    if result['status'] not in ('received', 'frozen', 'taken'):
        raise ValueError('Invalid receipt.')
    mail.mark(store, scope, item, result['status'], result.get('reason'), connection_id=result['connection_id'])


def check(store, session):
    """先锁定事件覆盖范围，再远程复核。新到的记录须另行检查。"""
    scope = mail.context(store)
    event = mail.event(store, session)
    if not event:
        return None
    owner = mail.identity(store, session)
    settings = peers.config(store)
    for item in mail.pending(store, 'received', scope=scope):
        if item['recipient']['agent_id'] != owner['agent_id']:
            continue
        _receipt(store, scope, item, lambda op, data: _request(store, settings, scope, op, data))
    if mail.event(store, session) == event:
        return event
    return None


def exchange(store, settings):
    scope = publish(store, settings)

    def request(op, data):
        return _request(store, settings, scope, op, data)

    def receipt(item, op):
        try:
            _receipt(store, scope, item, request, op)
        except Rejected as exc:
            # 领取后断开可能冻结尚未补交的回执。保留本地状态，下轮单独重试。
            if str(exc) in ('unsupported', 'instance_conflict', 'unregistered'):
                raise

    full = set()
    for item in mail.pending(store, scope=scope):
        recipient = item['recipient']
        inbox = (recipient['user_id'], recipient['device_id'])
        if inbox in full:
            continue
        try:
            _send(store, scope, item, request)
        except Rejected as exc:
            if str(exc) != 'queue_full':
                raise
            # 中心按用户和设备限制容量，同一收件箱后续消息不能插队。
            full.add(inbox)
    # 先读取本轮记录，避免同一封信转换状态后再次发出检查。
    receipts = [item for status in ('claimed', 'unconfirmed', 'received', 'frozen')
                for item in mail.pending(store, status, scope=scope)]
    for item in receipts:
        receipt(item, 'taken' if item['status'] == 'claimed' else 'check')
    for item in request('poll', dict(timeout=1))['items']:
        mail_files.download(store, item, request)
        mail.ingest(store, item, scope=scope)
        receipt(item, 'ack')


def run(store, stop):
    delay = 1
    while not stop.is_set():
        try:
            settings = peers.config(store)
            if not settings:
                stop.wait(1)
                continue
            exchange(store, settings)
            delay = 1
        except (ValueError, OSError, http.client.HTTPException, sqlite3.Error, KeyError, TypeError):
            stop.wait(delay)
            delay = min(30, delay * 2)
