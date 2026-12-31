"""本机工作台的逐会话授权。只记录经过本机问答通道的消息。"""
from pathlib import Path
import sqlite3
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


def _insert(db, codex, dsh):
    db.execute('INSERT INTO local_pairs (id, codex, dsh) VALUES (?, ?, ?) ON CONFLICT(codex,dsh) DO NOTHING',
               (uuid4().hex, codex, dsh))


def _legacy(monitor):
    # 旧配置只有接收端的监控键，必须先找到唯一的监控中发起端。迁移后即使断开也不能再导入。
    db = monitor.db
    if db.execute("SELECT 1 FROM local_migration WHERE name='pair'").fetchone():
        return False
    try:
        old = read_json(monitor.path.parent / 'consultation' / 'dsh_plugin' / 'pair.json')
    except (OSError, ValueError, RecursionError):
        return True
    if not old:
        return False
    if not isinstance(old, dict):
        return True
    source = [r for r in monitor.rows.values() if r['runtime'] == 'codex' and r['sid'] == old.get('codex')]
    target = [r for r in monitor.rows.values() if r['runtime'] == 'dsh' and r['key'] == old.get('key')
              and r['sid'] == old.get('dsh') and r['root'] == old.get('root')]
    if len(source) != 1 or len(target) != 1:
        return True
    _insert(db, source[0]['key'], target[0]['key'])
    db.execute("INSERT INTO local_migration VALUES ('pair')")
    return False


def _available(row, runtime):
    return row and row['runtime'] == runtime and row['status'] == 'ready' and row['archived'] is False


def _state(monitor, codex):
    db = monitor.db
    pending = _legacy(monitor)
    pairs = []
    for row in db.execute('SELECT id,codex,dsh,status,expires FROM local_pairs ORDER BY rowid'):
        item = dict(row)
        if item.pop('expires') is not None and row['expires'] <= time.time():
            item['status'] = 'expired'
        if not all(_available(monitor.rows.get(row[role]), role) for role in ('codex', 'dsh')):
            item['status'] = 'unavailable'
        pairs.append(item)
    messages = []
    if codex:
        if monitor.rows[codex]['runtime'] != 'codex':
            raise ValueError
        messages = [dict(r) for r in db.execute("""SELECT seq,pair,created,kind,body FROM local_messages
                    JOIN local_pairs ON local_pairs.id=local_messages.pair WHERE codex=? ORDER BY seq""", (codex,))]
    return dict(pairs=pairs, messages=messages, legacy_pending=pending)


def handle(monitor, action, data):
    """只接受监控键，路径、原会话编号和运行时均来自本机监控。"""
    with monitor.lock, monitor.db as db:
        codex = data.get('codex', '')
        if not isinstance(codex, str):
            raise ValueError
        if action == 'pair_state' and not data.keys() - {'codex'}:
            return _state(monitor, codex)
        if action == 'pair_add' and data.keys() == {'codex', 'targets'}:
            targets = data['targets']
            if (not _available(monitor.rows.get(codex), 'codex')
                    or not isinstance(targets, list) or not targets
                    or not all(isinstance(k, str) and _available(monitor.rows.get(k), 'dsh') for k in targets)
                    or len(set(targets)) != len(targets)):
                raise ValueError
            _legacy(monitor)
            for target in targets:
                _insert(db, codex, target)
            return {}
        if action == 'pair_remove' and data.keys() == {'id'} and isinstance(data['id'], str):
            if db.execute('DELETE FROM local_pairs WHERE id=?', (data['id'],)).rowcount != 1:
                raise KeyError
            return {}
        raise ValueError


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
