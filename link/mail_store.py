"""本机通讯设备、认证账号与会话绑定。"""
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


def context(store):
    with transaction(store) as db:
        row = db.execute('SELECT url,user_id,device_id,instance FROM installation').fetchone()
        if not row['instance'] or row['instance'] != peers.config(store).get('instance'):
            raise ValueError('Mail account unavailable.')
        return dict(row)


def bind(store, agent_id, session_id):
    """首次使用接入键作为地址，此后只允许在原账号和项目内换绑。"""
    with locked(store.root / 'native'), locked(store.root / 'cli_sessions'):
        session = sessions.get_session(store, session_id)
        if not session:
            raise ValueError('Session not found.')
        scope = context(store)
        project = session['project_id']
        with transaction(store) as db:
            current = db.execute('SELECT * FROM bindings WHERE agent_id=?', (agent_id,)).fetchone()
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
