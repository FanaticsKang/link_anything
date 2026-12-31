"""跨电脑配对的本地状态。调用方持有监控锁并统一提交事务，本模块不访问网络。"""
from hashlib import sha256
import json
from pathlib import PureWindowsPath
import time
from uuid import uuid4

from link import desktop_observer
from link.transcript_decoder import native_path

HISTORY = 200


def project_ok(row):
    # 读取工作树标记可能访问慢盘，调用者不持监控锁。
    return desktop_observer.project_path(native_path(row['root'])) == native_path(row['project'])


def setup(db) -> None:
    # 每次启动重新核实跨机项目，不能沿用上一次运行时的核验结论。
    db.execute('CREATE TEMP TABLE IF NOT EXISTS device_verified_projects (key TEXT PRIMARY KEY)')
    # 待办和同意只在本进程有效。同一事务保存最近拒绝的版本，不增加持久字段。
    db.execute('CREATE TEMP TABLE IF NOT EXISTS device_denials (agent_id TEXT PRIMARY KEY, denial TEXT NOT NULL)')
    db.execute("""CREATE TABLE IF NOT EXISTS device_bindings (
        agent_id TEXT PRIMARY KEY, center_url TEXT NOT NULL, user_id TEXT NOT NULL, device_id TEXT NOT NULL,
        key TEXT NOT NULL REFERENCES sessions(key) ON DELETE CASCADE, root TEXT NOT NULL, project TEXT NOT NULL,
        name_hash BLOB NOT NULL, card_revision TEXT NOT NULL,
        policy TEXT NOT NULL DEFAULT 'confirm' CHECK(policy IN ('deny', 'confirm', 'allow')),
        UNIQUE(center_url, user_id, device_id, key))""")
    db.execute("""CREATE TABLE IF NOT EXISTS device_pairs (
        agent_id TEXT NOT NULL REFERENCES device_bindings(agent_id) ON DELETE CASCADE,
        pair_id TEXT NOT NULL, revision TEXT NOT NULL, peer_device_id TEXT NOT NULL, peer_agent_id TEXT NOT NULL,
        PRIMARY KEY(agent_id, pair_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS device_revocations (
        center_url TEXT NOT NULL, user_id TEXT NOT NULL, device_id TEXT NOT NULL,
        pair_id TEXT NOT NULL, revision TEXT NOT NULL,
        PRIMARY KEY(center_url, user_id, device_id, pair_id, revision))""")
    db.execute("""CREATE TABLE IF NOT EXISTS device_messages (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, created REAL NOT NULL, agent_id TEXT NOT NULL, pair_id TEXT NOT NULL,
        message_id TEXT NOT NULL, event_id TEXT NOT NULL, incoming INTEGER NOT NULL,
        kind TEXT NOT NULL, body TEXT NOT NULL, ref TEXT, state TEXT,
        FOREIGN KEY(agent_id, pair_id) REFERENCES device_pairs ON DELETE CASCADE)""")
    db.execute('CREATE INDEX IF NOT EXISTS device_history ON device_messages(agent_id, pair_id, seq)')
    # 去重和原消息的方向、终态独立保留，历史正文裁剪不影响重试判定。
    db.execute("""CREATE TABLE IF NOT EXISTS device_seen (
        agent_id TEXT NOT NULL, pair_id TEXT NOT NULL, event_id TEXT NOT NULL,
        kind TEXT NOT NULL, incoming INTEGER NOT NULL, finished INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(agent_id, pair_id, event_id),
        FOREIGN KEY(agent_id, pair_id) REFERENCES device_pairs ON DELETE CASCADE)""")
    # 任务和工具调用只登记本机标识及进度，不存消息、参数、审批和原端输出。
    db.execute("""CREATE TABLE IF NOT EXISTS device_tasks (
        task_id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, pair_id TEXT NOT NULL, revision TEXT NOT NULL,
        message_id TEXT NOT NULL, source_instance TEXT NOT NULL, target_instance TEXT NOT NULL,
        native_turn TEXT, state TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0, UNIQUE(agent_id, message_id),
        FOREIGN KEY(agent_id, pair_id) REFERENCES device_pairs ON DELETE CASCADE)""")
    if 'revoked' not in {column['name'] for column in db.execute('PRAGMA table_info(device_tasks)')}:
        db.execute('ALTER TABLE device_tasks ADD COLUMN revoked INTEGER NOT NULL DEFAULT 0')
    db.execute("""CREATE TABLE IF NOT EXISTS device_calls (
        task_id TEXT NOT NULL REFERENCES device_tasks ON DELETE CASCADE,
        call_id TEXT NOT NULL, step INTEGER NOT NULL, skipped INTEGER NOT NULL,
        PRIMARY KEY(task_id, call_id), UNIQUE(task_id, step))""")
    # 重启后无法确定原端是否已收到投递。禁止恢复未完成的工作。
    db.execute("UPDATE device_tasks SET state='unknown' WHERE state IN ('reserved','submitted','running')")
    stale = db.execute("""SELECT DISTINCT key FROM device_bindings b JOIN sessions s USING(key)
                       WHERE s.archived=1 OR b.project IS NOT s.project OR b.root IS NOT s.root""").fetchall()
    for row in stale:
        retire(db, row['key'])


def retire(db, key: str) -> None:
    """原监控失效。先跨站点保存待撤销的代次，再级联清除绑定、配对与记录。"""
    db.execute("""INSERT OR IGNORE INTO device_revocations
               SELECT center_url,user_id,device_id,pair_id,revision FROM device_pairs
               JOIN device_bindings USING(agent_id) WHERE key=?""", (key,))
    db.execute('DELETE FROM device_bindings WHERE key=?', (key,))
    db.execute('DELETE FROM device_verified_projects WHERE key=?', (key,))


def bindings(db, scope: tuple) -> dict:
    return {r['key']: dict(r) for r in db.execute("""SELECT key,agent_id,root,project,name_hash,
            policy,card_revision,key IN (SELECT key FROM device_verified_projects) AS project_verified
            FROM device_bindings WHERE center_url=? AND user_id=? AND device_id=?""", scope)}


def _label(text, row):
    # 标题可由原应用自动生成，含路径或原生编号时回退到本机显示编号。
    text = text.strip()
    if (not text.isprintable() or PureWindowsPath(text).anchor or '/' in text or '\\' in text
            or desktop_observer._UUID.search(text) or row['key'] in text):
        return ''
    return text[:80]


def cards(db, scope: tuple, rows: dict) -> list[dict]:
    current = bindings(db, scope)
    result = []
    for key, row in rows.items():
        if row['runtime'] not in ('codex', 'dsh') or row['archived'] is True:
            continue
        # 运行时探测可能在锁外进行。拒绝已解除监控或已更换项目的旧快照。
        saved = db.execute("""SELECT status,archived,key IN (SELECT key FROM device_verified_projects) AS project_verified
                           FROM sessions WHERE key=? AND runtime=? AND home=? AND sid=? AND root=? AND project=?""",
                           (key, row['runtime'], row['home'], row['sid'], row['root'], row['project'])).fetchone()
        if not saved or saved['archived']:
            continue
        binding = current.get(key)
        if binding and (binding['project'], binding['root']) != (row['project'], row['root']):
            retire(db, key)
            continue
        ready = (saved['project_verified'] and row['status'] == saved['status'] == 'ready'
                 and row['archived'] is False and saved['archived'] == 0)
        if not binding and not ready:
            continue
        name = _label(row['custom_name'] or row['native_title'] or '', row) or f"会话 {row['number']}"
        digest = sha256(name.encode()).digest()
        if not binding:
            binding = dict(agent_id=uuid4().hex, policy='confirm', card_revision=uuid4().hex)
            db.execute("""INSERT INTO device_bindings
                       (center_url,user_id,device_id,key,root,project,name_hash,agent_id,card_revision)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                       (*scope, key, row['root'], row['project'], digest, binding['agent_id'], binding['card_revision']))
        elif digest != binding['name_hash']:
            binding['card_revision'] = uuid4().hex
            db.execute('UPDATE device_bindings SET name_hash=?,card_revision=? WHERE agent_id=?',
                       (digest, binding['card_revision'], binding['agent_id']))
        state = row.get('state')
        if not ready or state not in ('idle', 'busy', 'closed'):
            state = 'unavailable'
        caps = row.get('capabilities', {}) if state != 'unavailable' else {}
        agent_id = binding['agent_id']
        result.append(dict(device_id=scope[2], agent_id=agent_id, runtime=row['runtime'], name=name,
                           project_label=_label(PureWindowsPath(row['project']).name, row),
                           short_id=agent_id[:8], state=state, policy=binding['policy'],
                           capabilities={k: caps.get(k) is True for k in ('identify', 'read', 'execute')},
                           card_revision=binding['card_revision']))
    return result


def set_policy(db, scope: tuple, key: str, expected: str, policy: str) -> str:
    if policy not in ('deny', 'confirm', 'allow'):
        raise ValueError('invalid_policy')
    revision = uuid4().hex
    changed = db.execute("""UPDATE device_bindings SET policy=?,card_revision=?
                         WHERE center_url=? AND user_id=? AND device_id=? AND key=? AND card_revision=?""",
                         (policy, revision, *scope, key, expected))
    if not changed.rowcount:
        raise ValueError('stale_card')
    if policy == 'deny':
        db.execute("""INSERT OR REPLACE INTO device_denials
                   SELECT agent_id,card_revision FROM device_bindings
                   WHERE center_url=? AND user_id=? AND device_id=? AND key=?""", (*scope, key))
        # 终态可能还在等回传。即便随后再次放宽权限，原任务也不能恢复回传。
        db.execute("""UPDATE device_tasks SET revoked=1 WHERE agent_id=(
                   SELECT agent_id FROM device_bindings WHERE center_url=? AND user_id=? AND device_id=? AND key=?)""",
                   (*scope, key))
    return revision


def connections(db, scope: tuple) -> list[dict]:
    return [dict(r) for r in db.execute("""SELECT key,agent_id,root,project,policy,card_revision,
            key IN (SELECT key FROM device_verified_projects) AS project_verified,
            pair_id,revision,peer_device_id,peer_agent_id FROM device_pairs JOIN device_bindings USING(agent_id)
            WHERE center_url=? AND user_id=? AND device_id=?""", scope)]


def pending(db, scope: tuple) -> list[dict]:
    return [dict(r) for r in db.execute("""SELECT pair_id,revision FROM device_revocations
            WHERE center_url=? AND user_id=? AND device_id=?""", scope)]


def disconnect(db, scope: tuple, pair_id: str, revision: str) -> bool:
    for edge in connections(db, scope):
        if (edge['pair_id'], edge['revision']) != (pair_id, revision):
            continue
        db.execute('INSERT OR IGNORE INTO device_revocations VALUES (?,?,?,?,?)', (*scope, pair_id, revision))
        db.execute('DELETE FROM device_pairs WHERE agent_id=? AND pair_id=?', (edge['agent_id'], pair_id))
        return True
    return False


def sync(db, scope: tuple, pairs: list) -> None:
    """应用本机完整配对快照。旧轮询不能恢复本机待撤销或已失去原绑定的连接。"""
    if len({p['pair_id'] for p in pairs}) != len(pairs):
        raise ValueError('invalid_pair')
    agents = {r['agent_id'] for r in bindings(db, scope).values()}
    blocked = {(r['pair_id'], r['revision']) for r in pending(db, scope)}
    previous = {(r['agent_id'], r['pair_id'], r['revision'], r['peer_device_id'], r['peer_agent_id'])
                for r in connections(db, scope)}
    active = set()
    for pair in pairs:
        local, peer = pair['left'], pair['right']
        if peer['device_id'] == scope[2]:
            local, peer = peer, local
        if local['device_id'] != scope[2] or peer['device_id'] == scope[2]:
            raise ValueError('invalid_pair')
        pair_id, revision = pair['pair_id'], pair['revision']
        if (pair_id, revision) in blocked:
            continue
        if local['agent_id'] not in agents:
            db.execute('INSERT OR IGNORE INTO device_revocations VALUES (?,?,?,?,?)', (*scope, pair_id, revision))
            continue
        active.add((local['agent_id'], pair_id, revision, peer['device_id'], peer['agent_id']))
    db.executemany('DELETE FROM device_pairs WHERE agent_id=? AND pair_id=?',
                   (edge[:2] for edge in previous - active))
    db.executemany('INSERT INTO device_pairs VALUES (?,?,?,?,?)', active - previous)


def receipt_id(event: dict) -> str:
    """回执同时绑定完整原消息，历史裁剪后仍能拒绝同号异文或替换实例。"""
    return sha256(json.dumps(event, sort_keys=True).encode()).hexdigest()


def reserve(db, scope: tuple, event: dict) -> bool:
    """调用方已核验在线实例和授权。仅对本机已接收、未结束的原消息首次占用。"""
    if (event.get('kind') != 'message' or not event.get('message_id')
            or event.get('event_id') != event['message_id']
            or not event.get('source_instance') or not event.get('target_instance')):
        return False
    edge = next((r for r in connections(db, scope) if r['pair_id'] == event.get('pair_id')), None)
    if (not edge or not edge['project_verified'] or edge['policy'] == 'deny'
            or edge['revision'] != event.get('revision')
            or event.get('target') != dict(device_id=scope[2], agent_id=edge['agent_id'])
            or event.get('source') != dict(device_id=edge['peer_device_id'], agent_id=edge['peer_agent_id'])):
        return False
    inserted = db.execute("""INSERT INTO device_tasks
            (task_id,agent_id,pair_id,revision,message_id,source_instance,target_instance,state)
            SELECT ?,agent_id,pair_id,?,m.event_id,?,?,'reserved'
            FROM device_seen m JOIN device_seen r USING(agent_id,pair_id)
            WHERE agent_id=? AND pair_id=? AND m.event_id=? AND m.kind='message' AND m.incoming=1 AND m.finished=0
            AND r.event_id=? AND r.kind='received' AND r.incoming=0 ON CONFLICT DO NOTHING""",
            (uuid4().hex, edge['revision'], event['source_instance'], event['target_instance'],
             edge['agent_id'], edge['pair_id'], event['message_id'], receipt_id(event)))
    return inserted.rowcount == 1


def bind_turn(db, task_id: str, native_turn: str) -> bool:
    """第一次收到原端工具或终态时固定原生轮次，之后只能由相同轮次继续。"""
    bound = db.execute("""UPDATE device_tasks SET native_turn=? WHERE task_id=? AND state IN ('submitted','running')
                       AND (native_turn IS NULL OR native_turn=?)""", (native_turn, task_id, native_turn))
    return bound.rowcount == 1


def record(db, scope: tuple, event: dict) -> bool:
    """只向当前配对代次追加新事件，断开后拒绝迟到回执。"""
    edge = next((r for r in connections(db, scope) if r['pair_id'] == event['pair_id']), None)
    if not edge or not edge['project_verified'] or edge['revision'] != event['revision']:
        return False
    local = dict(device_id=scope[2], agent_id=edge['agent_id'])
    peer = dict(device_id=edge['peer_device_id'], agent_id=edge['peer_agent_id'])
    incoming = event['target'] == local
    if (event['source'], event['target']) != ((peer, local) if incoming else (local, peer)):
        return False
    key = edge['agent_id'], edge['pair_id']
    kind, message_id, event_id = event['kind'], event['message_id'], event['event_id']
    if kind not in ('message', 'received', 'question', 'supplement', 'status', 'result'):
        return False
    if (kind == 'message') != (event_id == message_id):
        return False
    if kind != 'message':
        root = db.execute("""SELECT incoming FROM device_seen WHERE agent_id=? AND pair_id=?
                          AND event_id=? AND kind='message' AND finished=0""", (*key, message_id)).fetchone()
        if not root or (root['incoming'] == incoming) != (kind == 'supplement'):
            return False
    inserted = db.execute("""INSERT INTO device_seen(agent_id,pair_id,event_id,kind,incoming)
                          VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING""", (*key, event_id, kind, incoming))
    if not inserted.rowcount:
        return False
    if kind == 'result':
        db.execute('UPDATE device_seen SET finished=1 WHERE agent_id=? AND pair_id=? AND event_id=?',
                   (*key, message_id))
        if not incoming:
            db.execute("""UPDATE device_tasks SET state=? WHERE agent_id=? AND pair_id=? AND message_id=?
                       AND state IN ('reserved','submitted','running')""", (event.get('state'), *key, message_id))
    db.execute("""INSERT INTO device_messages(created,agent_id,pair_id,message_id,event_id,incoming,kind,body,ref,state)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
               (time.time(), *key, message_id, event_id, incoming, kind, event['body'],
                event.get('ref'), event.get('state')))
    db.execute("""DELETE FROM device_messages WHERE agent_id=? AND pair_id=? AND seq<=(
               SELECT seq FROM device_messages WHERE agent_id=? AND pair_id=? ORDER BY seq DESC LIMIT 1 OFFSET ?)""",
               (*key, *key, HISTORY))
    return True
