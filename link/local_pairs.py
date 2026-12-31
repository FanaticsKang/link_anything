"""本机工作台的逐会话授权。只记录经过本机问答通道的消息。"""
import os
import time
from uuid import uuid4

from link.ported import read_json

ACTIONS = {'pair_state', 'pair_add', 'pair_remove'}
HISTORY = 200


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS local_pairs (
        id TEXT PRIMARY KEY, codex TEXT NOT NULL REFERENCES sessions(key) ON DELETE CASCADE,
        dsh TEXT NOT NULL REFERENCES sessions(key) ON DELETE CASCADE,
        status TEXT NOT NULL DEFAULT 'idle', job TEXT, expires REAL, question TEXT,
        UNIQUE(codex, dsh))""")
    db.execute("""CREATE TABLE IF NOT EXISTS local_messages (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        pair TEXT NOT NULL REFERENCES local_pairs(id) ON DELETE CASCADE,
        created REAL NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL)""")
    db.execute('CREATE INDEX IF NOT EXISTS local_history ON local_messages(pair, seq)')
    db.execute('CREATE TABLE IF NOT EXISTS local_migration (name TEXT PRIMARY KEY)')


def counts(db):
    totals = {}
    for edge in db.execute('SELECT codex,dsh FROM local_pairs'):
        for key in edge:
            totals[key] = totals.get(key, 0) + 1
    return totals


def _insert(db, codex, dsh):
    db.execute('INSERT INTO local_pairs (id, codex, dsh) VALUES (?, ?, ?) ON CONFLICT(codex,dsh) DO NOTHING',
               (uuid4().hex, codex, dsh))


def migrate(db, path):
    # 旧配置只有接收端的监控键，必须先找到唯一的监控中发起端。迁移后即使断开也不能再导入。
    if db.execute("SELECT 1 FROM local_migration WHERE name='pair'").fetchone():
        return False
    try:
        old = read_json(path.parent / 'consultation' / 'dsh_plugin' / 'pair.json')
    except (OSError, ValueError, RecursionError):
        return True
    if not old:
        return False
    if not isinstance(old, dict):
        return True
    source = [r for r in db.execute("SELECT key,sid FROM sessions WHERE runtime='codex'")
              if r['sid'] == old.get('codex')]
    target = [r for r in db.execute("SELECT key,sid,root FROM sessions WHERE runtime='dsh'")
              if r['key'] == old.get('key') and r['sid'] == old.get('dsh') and r['root'] == old.get('root')]
    if len(source) != 1 or len(target) != 1:
        return True
    _insert(db, source[0]['key'], target[0]['key'])
    db.execute("INSERT INTO local_migration VALUES ('pair')")
    return False


def _available(row, runtime):
    return row and row['runtime'] == runtime and row['status'] == 'ready' and row['archived'] is False


def _plugin(folder):
    # 保留原端插件的安装选择，只检测默认链接目录中的协议版本。
    try:
        source = folder / 'dsh_plugin' / 'index.js'
        if not source.is_file():
            return 'missing'
        return '' if 'routes.json' in source.read_text(encoding='utf-8') else 'outdated'
    except (ValueError, OSError):
        return 'unavailable'


def _state(monitor, codex, cursor):
    db = monitor.db
    pending = migrate(db, monitor.path)
    pairs = []
    for row in db.execute('SELECT id,codex,dsh,status,expires FROM local_pairs ORDER BY rowid'):
        item = dict(row)
        if item.pop('expires') is not None and row['expires'] <= time.time():
            item['status'] = 'expired'
        if not all(_available(monitor.rows.get(row[role]), role) for role in ('codex', 'dsh')):
            item['status'] = 'unavailable'
        pairs.append(item)
    state = dict(pairs=pairs, messages=[], legacy_pending=pending,
                 plugin=_plugin(monitor.path.parent / 'consultation'))
    if not codex:
        return state
    if monitor.rows[codex]['runtime'] != 'codex':
        raise ValueError
    # 授权代次也参与比较，断开旧连接时即使末条序号未变也要刷新。
    latest = db.execute("""SELECT max(seq) FROM local_messages JOIN local_pairs
                         ON local_pairs.id=local_messages.pair WHERE codex=?""", (codex,)).fetchone()[0]
    state['cursor'] = str(latest) + '/' + '/'.join(p['id'] for p in pairs if p['codex'] == codex)
    if cursor == state['cursor']:
        del state['messages']
        return state
    state['messages'] = [dict(r) for r in db.execute("""SELECT seq,pair,created,kind,body FROM local_messages
                         JOIN local_pairs ON local_pairs.id=local_messages.pair WHERE codex=? AND seq<=?
                         ORDER BY seq""", (codex, latest))]
    return state


def handle(monitor, action, data):
    """只接受监控键，路径、原会话编号和运行时均来自本机监控。"""
    with monitor.lock, monitor.db as db:
        codex = data.get('codex', '')
        if not isinstance(codex, str):
            raise ValueError
        if action == 'pair_state' and not data.keys() - {'codex', 'cursor'}:
            if not isinstance(data.get('cursor', ''), str):
                raise ValueError
            return _state(monitor, codex, data.get('cursor', ''))
        if action == 'pair_add' and data.keys() == {'codex', 'targets'}:
            targets = data['targets']
            if (not _available(monitor.rows.get(codex), 'codex')
                    or not isinstance(targets, list) or not targets
                    or not all(isinstance(k, str) and _available(monitor.rows.get(k), 'dsh') for k in targets)
                    or len(set(targets)) != len(targets)):
                raise ValueError
            migrate(db, monitor.path)
            for target in targets:
                _insert(db, codex, target)
            return {}
        if action == 'pair_remove' and data.keys() == {'id'} and isinstance(data['id'], str):
            if db.execute('DELETE FROM local_pairs WHERE id=?', (data['id'],)).rowcount != 1:
                raise KeyError
            return {}
        raise ValueError


def resolve(db, source, target=None, question=None):
    """按当前 Codex 身份和目标或反问号查找唯一授权。"""
    rows = db.execute("""SELECT p.id AS uid, c.sid AS codex, d.sid AS dsh, d.root, d.key, d.home
        FROM local_pairs p JOIN sessions c ON c.key=p.codex JOIN sessions d ON d.key=p.dsh
        WHERE c.runtime='codex' AND c.sid=? AND c.root=? AND c.home=? AND c.archived=0
        AND d.runtime='dsh' AND d.archived=0 AND (d.sid=? OR p.question=?)""",
                      (source['sid'], source['root'], os.path.normcase(source['home']), target, question)).fetchall()
    return dict(rows[0]) if len(rows) == 1 else None


def first(db, uid, job):
    row = db.execute("""SELECT job FROM local_pairs WHERE dsh=(SELECT dsh FROM local_pairs WHERE id=?)
                     AND job IS NOT NULL AND expires>? ORDER BY expires, rowid LIMIT 1""",
                     (uid, time.time())).fetchone()
    return row is not None and row[0] == job


def claim(db, uid, job, expires, body):
    with db:
        updated = db.execute("""UPDATE local_pairs SET job=?,expires=?,question=NULL WHERE id=?
                             AND (job IS NULL OR expires<=?)""", (job, expires, uid, time.time()))
        if not updated.rowcount:
            return False
        return record(db, uid, 'queued', [('ask', body)], job=job)


def record(db, uid, status, messages, *, job=None, question=None, finished=False):
    """校验当前授权代次并原子追加同一轮消息，撤权后丢弃迟到回执。"""
    with db:
        changed = db.execute("""UPDATE local_pairs SET status=?, question=?,
            job=CASE WHEN ? THEN NULL ELSE job END, expires=CASE WHEN ? THEN NULL ELSE expires END
            WHERE id=? AND job IS ?""", (status, question, finished, finished, uid, job))
        if not changed.rowcount:
            return False
        if messages:
            db.executemany('INSERT INTO local_messages(pair,created,kind,body) VALUES (?,?,?,?)',
                           [(uid, time.time(), kind, body) for kind, body in messages])
            db.execute("""DELETE FROM local_messages WHERE pair=? AND seq NOT IN (
                SELECT seq FROM local_messages WHERE pair=? ORDER BY seq DESC LIMIT ?)""", (uid, uid, HISTORY))
        return True
