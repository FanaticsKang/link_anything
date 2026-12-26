"""本机通讯身份、收发记录和领取进度。"""
import json
import sqlite3
import uuid
from contextlib import closing, contextmanager

from link import peers, sessions
from link.ported import locked


@contextmanager
def transaction(store):
    with closing(sqlite3.connect(store.root / 'mail.sqlite3')) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN IMMEDIATE')
        db.execute("""
            CREATE TABLE IF NOT EXISTS installation (
                id INTEGER PRIMARY KEY CHECK(id=1), device_id TEXT NOT NULL,
                instance TEXT, url TEXT, user_id TEXT
            )
        """)
        db.execute('INSERT OR IGNORE INTO installation(id,device_id) VALUES(1,?)', (uuid.uuid4().hex,))
        db.execute("""
            CREATE TABLE IF NOT EXISTS bindings (
                agent_id TEXT PRIMARY KEY, url TEXT NOT NULL, user_id TEXT NOT NULL,
                project_id TEXT NOT NULL, session_id TEXT UNIQUE, binding_version INTEGER NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                record_id INTEGER PRIMARY KEY, url TEXT NOT NULL, owner TEXT NOT NULL,
                direction TEXT NOT NULL, sender TEXT NOT NULL, message_id TEXT NOT NULL,
                conversation_id TEXT NOT NULL, seq INTEGER, envelope TEXT NOT NULL,
                status TEXT NOT NULL, reason TEXT, accepted INTEGER DEFAULT 0, pending_reply INTEGER DEFAULT 0,
                original_attachments TEXT,
                UNIQUE(url,owner,direction,sender,message_id)
            )
        """)
        if not any(column['name'] == 'original_attachments' for column in db.execute('PRAGMA table_info(messages)')):
            db.execute('ALTER TABLE messages ADD COLUMN original_attachments TEXT')
        db.execute("""
            CREATE TABLE IF NOT EXISTS events (
                agent_id TEXT PRIMARY KEY, binding_version INTEGER, event_id TEXT, records TEXT
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS publication (
                url TEXT, user_id TEXT, agents TEXT DEFAULT '[]', version INTEGER DEFAULT 0,
                published INTEGER DEFAULT 0, error TEXT DEFAULT '', PRIMARY KEY(url,user_id)
            )
        """)
        db.execute('CREATE TABLE IF NOT EXISTS registration(id INTEGER PRIMARY KEY, instance TEXT, error TEXT)')
        db.execute("""CREATE TABLE IF NOT EXISTS mail_notices (
            agent_id TEXT PRIMARY KEY, version INTEGER, handover TEXT,
            event TEXT, sent REAL, watcher TEXT, listening REAL, ready TEXT
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS connections (
            url TEXT, owner TEXT, connection_id TEXT, peer TEXT,
            PRIMARY KEY(url,owner,connection_id)
        )""")
        yield db


def device_id(store):
    with transaction(store) as db:
        return db.execute('SELECT device_id FROM installation').fetchone()[0]


def account(store, settings, user_id):
    """仅接受当前配置经通讯注册确认的账号。"""
    with locked(store.root / 'native'):
        if not settings or settings != peers.config(store) or not isinstance(user_id, str) or not user_id:
            raise ValueError('Invalid mail account.')
        with transaction(store) as db:
            db.execute('UPDATE installation SET instance=?, url=?, user_id=?',
                       (settings['instance'], settings['url'], user_id))


def _scope(db, store, expected=None):
    row = db.execute('SELECT url,user_id,device_id,instance FROM installation').fetchone()
    if not row['instance'] or row['instance'] != peers.config(store).get('instance'):
        raise ValueError('Mail account unavailable.')
    if expected is not None and dict(row) != expected:
        raise ValueError('Mail account changed.')
    return dict(row)


def context(store):
    with transaction(store) as db:
        return _scope(db, store)


def bind(store, agent_id, session_id, *, expected_version=None, instance=None):
    """首次使用接入键作为地址，此后只允许在原账号和项目内换绑。"""
    with locked(store.root / 'native'), locked(store.root / 'cli_sessions'):
        session = sessions.get_session(store, session_id)
        if not session:
            raise ValueError('Session not found.')
        project = session['project_id']
        with transaction(store) as db:
            scope = _scope(db, store)
            current = db.execute('SELECT * FROM bindings WHERE agent_id=?', (agent_id,)).fetchone()
            if instance is not None and scope['instance'] != instance:
                raise RuntimeError('通讯账号已更改，请刷新')
            # 版本零仅允许首次创建，旧窗口不能覆盖另一窗口刚完成的换绑。
            actual_version = current['binding_version'] if current else 0
            if expected_version is not None and actual_version != expected_version:
                raise RuntimeError('绑定已更改，请刷新')
            if not current and agent_id != session_id:
                raise ValueError('Unknown mail identity.')
            if current:
                if (current['url'], current['user_id'], current['project_id']) != (
                        scope['url'], scope['user_id'], project):
                    raise ValueError('Mail identity outside current scope.')
                if current['session_id'] == session_id:
                    return current['binding_version']
            if db.execute('SELECT 1 FROM bindings WHERE session_id=?', (session_id,)).fetchone():
                raise ValueError('Session already bound.')
            version = current['binding_version'] + 1 if current else 1
            db.execute("""
                INSERT INTO bindings(agent_id,url,user_id,project_id,session_id,binding_version)
                VALUES(?,?,?,?,?,?)
                ON CONFLICT(agent_id) DO UPDATE SET session_id=excluded.session_id,
                    binding_version=excluded.binding_version
            """, (agent_id, scope['url'], scope['user_id'], project, session_id, version))
            pending = needs_handover(db, session_id)
            db.execute('INSERT OR REPLACE INTO mail_notices(agent_id,version,handover) VALUES(?,?,?)',
                       (agent_id, version, 'h' + uuid.uuid4().hex if pending else None))
            return version


def revoke_session(store, session_id):
    """调用方持有原生与会话锁。"""
    if not (store.root / 'mail.sqlite3').exists():
        return
    with transaction(store) as db:
        db.execute('UPDATE bindings SET session_id=NULL, binding_version=binding_version+1 WHERE session_id=?',
                   (session_id,))


def bound_identity(db, session_id):
    row = db.execute("""
        SELECT user_id,device_id,agent_id,binding_version
        FROM bindings JOIN installation USING(url,user_id)
        WHERE session_id=? AND instance IS NOT NULL
    """, (session_id,)).fetchone()
    if not row:
        raise ValueError('Session not bound.')
    return dict(row)


def identity(store, session):
    with transaction(store) as db:
        return bound_identity(db, session['agent_id'])


def needs_handover(db, session_id):
    owner = _address(bound_identity(db, session_id))
    return db.execute("""SELECT 1 FROM messages WHERE url=(SELECT url FROM installation)
        AND owner=? AND direction='in' AND status IN ('claimed','taken') AND pending_reply=1""",
                      (_encode(owner),)).fetchone() is not None


def _encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _address(data):
    return {key: data[key] for key in ('user_id', 'device_id', 'agent_id')}


def _save(db, scope, item, direction, status):
    owner = item['sender' if direction == 'out' else 'recipient']
    if any(scope[key] != owner[key] for key in ('user_id', 'device_id')):
        raise ValueError('Wrong mail device.')
    key = (scope['url'], _encode(owner), direction, _encode(item['sender']), item['message_id'])
    existing = db.execute("""
        SELECT envelope,original_attachments FROM messages
        WHERE url=? AND owner=? AND direction=? AND sender=? AND message_id=?
    """, key).fetchone()
    if existing:
        # 恢复时中心可替换连接，本地附件描述也可能已更新。按首次投递内容去重。
        original = json.loads(existing['envelope'])
        if existing['original_attachments'] is not None:
            original['attachments'] = json.loads(existing['original_attachments'])
        if direction == 'in':
            original.pop('connection_id', None)
            item = {key: value for key, value in item.items() if key != 'connection_id'}
        if original != item:
            raise ValueError('Message conflict.')
        return False
    db.execute("""
        INSERT INTO messages(url,owner,direction,sender,message_id,conversation_id,seq,envelope,status,
                             original_attachments)
        VALUES(?,?,?,?,?,?,?,?,?,?)
    """, (*key, item['conversation_id'], item.get('seq'), _encode(item), status,
          _encode(item['attachments']) if 'attachments' in item else None))
    return True


def enqueue(store, session, envelope):
    with transaction(store) as db:
        scope = _scope(db, store)
        sender = _address(bound_identity(db, session['agent_id']))
        if envelope.get('sender', sender) != sender:
            raise ValueError('Invalid sender.')
        if db.execute("""SELECT 1 FROM connections WHERE url=? AND owner=? AND connection_id=?
                         AND peer IS NULL""", (scope['url'], _encode(sender), envelope.get('connection_id'))).fetchone():
            raise ValueError('Disconnected.')
        item = dict(envelope, sender=sender)
        item.setdefault('message_id', uuid.uuid4().hex)
        item.setdefault('conversation_id', uuid.uuid4().hex)
        _save(db, scope, item, 'out', 'pending')
        return item['message_id']


def ingest(store, envelope, *, scope=None):
    with transaction(store) as db:
        return _save(db, _scope(db, store, scope), envelope, 'in', 'unconfirmed')


def _record(row):
    return dict(json.loads(row['envelope']), record_id=row['record_id'], direction=row['direction'],
                status=row['status'], reason=row['reason'], pending_reply=bool(row['pending_reply']))


def pending(store, status='pending', *, scope=None):
    """同步线程按状态读取当前账号记录。"""
    with transaction(store) as db:
        current = _scope(db, store, scope)
        return [_record(row) for row in db.execute("""
            SELECT * FROM messages WHERE url=? AND json_extract(owner,'$.user_id')=?
            AND status=? ORDER BY record_id
        """, (current['url'], current['user_id'], status))]


def mark(store, scope, item, status, reason=None, *, connection_id=None, attachments=None):
    """回执按原始发送地址关联。已领取项只允许补交领取确认。"""
    outgoing = status in ('stored', 'rejected')
    if not outgoing and status not in ('received', 'frozen', 'taken'):
        raise ValueError('Invalid mail status.')
    direction = 'out' if outgoing else 'in'
    owner = item['sender' if outgoing else 'recipient']
    with transaction(store) as db:
        _scope(db, store, scope)
        row = db.execute("""
            SELECT * FROM messages WHERE url=? AND owner=? AND direction=? AND sender=? AND message_id=?
        """, (scope['url'], _encode(owner), direction, _encode(item['sender']), item['message_id'])).fetchone()
        if not row:
            raise ValueError('Unknown message.')
        if outgoing and row['status'] != 'pending':
            return
        if status == 'taken' and row['status'] != 'claimed':
            return
        if status != 'taken' and row['status'] in ('claimed', 'taken'):
            return
        message = json.loads(row['envelope'])
        if connection_id:
            message['connection_id'] = connection_id
        if attachments is not None:
            message['attachments'] = attachments
        db.execute('UPDATE messages SET status=?,reason=?,envelope=? WHERE record_id=?',
                   (status, reason, _encode(message), row['record_id']))
        if row['accepted'] or status not in ('stored', 'received'):
            return
        db.execute('UPDATE messages SET accepted=1 WHERE record_id=?', (row['record_id'],))
        if message['kind'] == 'request':
            # 回信可能先于本机发件回执到达。
            db.execute("""
                UPDATE messages SET pending_reply=NOT EXISTS (
                    SELECT 1 FROM messages WHERE url=? AND owner=? AND direction<>? AND accepted=1
                    AND sender=? AND conversation_id=? AND json_extract(envelope,'$.reply_to')=?
                    AND json_extract(envelope,'$.recipient')=?
                ) WHERE record_id=?
            """, (scope['url'], row['owner'], direction, _encode(message['recipient']),
                  message['conversation_id'], message['message_id'], row['sender'], row['record_id']))
        if message.get('reply_to'):
            db.execute("""
                UPDATE messages SET pending_reply=0 WHERE url=? AND owner=? AND direction<>?
                AND sender=? AND message_id=? AND conversation_id=?
                AND json_extract(envelope,'$.recipient')=? AND pending_reply=1
            """, (scope['url'], row['owner'], direction, _encode(message['recipient']),
                  message['reply_to'], message['conversation_id'], _encode(message['sender'])))


def history(store, session, conversation_id=None, before=None):
    with transaction(store) as db:
        scope = _scope(db, store)
        owner = _address(bound_identity(db, session['agent_id']))
        return [_record(row) for row in db.execute("""
            SELECT * FROM messages WHERE url=? AND owner=?
            AND (direction='out' OR status IN ('claimed','taken'))
            AND (? IS NULL OR conversation_id=?) AND (? IS NULL OR record_id<?)
            ORDER BY record_id DESC LIMIT 50
        """, (scope['url'], _encode(owner), conversation_id, conversation_id, before, before))]


def _unread(db, url, owner):
    return db.execute("""
        SELECT * FROM messages WHERE url=? AND owner=? AND status='received' ORDER BY seq
    """, (url, _encode(_address(owner)))).fetchall()


def event(store, session):
    """同一绑定和同一批未读记录复用一个事件。"""
    with transaction(store) as db:
        scope = _scope(db, store)
        owner = bound_identity(db, session['agent_id'])
        records = [row['record_id'] for row in _unread(db, scope['url'], owner)]
        if not records:
            db.execute('DELETE FROM events WHERE agent_id=?', (owner['agent_id'],))
            return None
        key = (owner['agent_id'], owner['binding_version'])
        current = db.execute('SELECT * FROM events WHERE agent_id=? AND binding_version=?', key).fetchone()
        previous = json.loads(current['records']) if current else []
        if previous and previous == records[:len(previous)]:
            return current['event_id']
        event_id = uuid.uuid4().hex
        db.execute('INSERT OR REPLACE INTO events VALUES(?,?,?,?)', (*key, event_id, _encode(records)))
        return event_id


def take(store, session, event):
    """调用方先向中心复核权限。事务内仅领取事件覆盖的未读前缀。"""
    with transaction(store) as db:
        scope = _scope(db, store)
        owner = bound_identity(db, session['agent_id'])
        current = db.execute("""
            SELECT records FROM events WHERE agent_id=? AND binding_version=? AND event_id=?
        """, (owner['agent_id'], owner['binding_version'], event)).fetchone()
        if not current:
            raise ValueError('Invalid mail event.')
        records = json.loads(current['records'])
        rows = _unread(db, scope['url'], owner)[:len(records)]
        if [row['record_id'] for row in rows] != records:
            raise ValueError('Mail event changed.')
        db.executemany("UPDATE messages SET status='claimed' WHERE record_id=?", [(rid,) for rid in records])
        db.execute('DELETE FROM events WHERE agent_id=?', (owner['agent_id'],))
        return [dict(_record(row), status='claimed') for row in rows]


def inbox(store, session):
    with transaction(store) as db:
        scope = _scope(db, store)
        owner = bound_identity(db, session['agent_id'])
        return [dict(record_id=row['record_id'], message_id=row['message_id'],
                     conversation_id=row['conversation_id'], status=row['status'])
                for row in _unread(db, scope['url'], owner)]


def reply_target(store, session, message_id):
    with transaction(store) as db:
        scope = _scope(db, store)
        owner = _address(bound_identity(db, session['agent_id']))
        rows = db.execute("""
            SELECT envelope FROM messages WHERE url=? AND owner=? AND message_id=?
            AND direction='in' AND status IN ('claimed','taken') LIMIT 2
        """, (scope['url'], _encode(owner), message_id)).fetchall()
        if len(rows) != 1:
            raise ValueError('Expected one claimed message.')
        return json.loads(rows[0]['envelope'])


def connections(store, session, *, refresh=None, remove=None, lookup=None, add=None, scope=None):
    """仅缓存中心确认的关系，换绑后按稳定地址继承。"""
    with transaction(store) as db:
        if scope is None:
            scope = _scope(db, store)
            owner = _address(bound_identity(db, session['agent_id']))
        else:
            # 工作台按已校验的稳定地址管理，原会话离开后仍可断开。
            _scope(db, store, scope)
            owner = _address(dict(scope, agent_id=session['agent_id']))
        key = (scope['url'], _encode(owner))
        if add:
            db.execute('INSERT OR REPLACE INTO connections VALUES(?,?,?,?)', (*key, add[0], _encode(add[1])))
        if refresh is not None:
            db.execute('DELETE FROM connections WHERE url=? AND owner=? AND peer IS NOT NULL', key)
        if remove:
            # 保留主动断开的编号，阻止按历史消息离线回信。
            db.execute('INSERT OR REPLACE INTO connections VALUES(?,?,?,NULL)', (*key, remove))
        for item in refresh or []:
            if owner not in (item['sender'], item['recipient']):
                raise ValueError('Invalid connection.')
            peer = item['recipient'] if item['sender'] == owner else item['sender']
            db.execute('INSERT OR IGNORE INTO connections VALUES(?,?,?,?)', (*key, item['connection_id'], _encode(peer)))
        if lookup:
            row = db.execute('SELECT peer FROM connections WHERE url=? AND owner=? AND connection_id=?',
                             (*key, lookup)).fetchone()
            if row and row[0]:
                return json.loads(row[0])
