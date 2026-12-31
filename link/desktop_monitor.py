"""托盘持有的本地会话监控。原生读取在各自的线程完成，索引和快照同步更新。"""
import os
from pathlib import Path
import sqlite3
from threading import Event, Lock, Thread, current_thread
from time import monotonic
from uuid import uuid4

from link import desktop_observer, device_pairs, local_pairs
from link.transcript_decoder import native_path

INTERVAL = 1
RETRY_INTERVAL = 10
NATIVE_FIELDS = ('status', 'reason', 'updated', 'version', 'cursor', 'task', 'inputs',
                 'replies', 'turns', 'archived', 'native_title', 'title_stale')


def _identity(row):
    return row['runtime'], os.path.normcase(row['home']), row['sid']


def _public(row):
    result = {key: value for key, value in row.items() if key not in ('home', 'turns', 'cursor')}
    result['display_name'] = row['custom_name'] or row['native_title'] or f"会话 {row['number']}"
    return result


class DesktopMonitor:
    device_enabled = False

    def __init__(self, data_root):
        self.path = Path(data_root) / 'desktop_monitor.sqlite3'
        self.lock = Lock()
        self.db = None
        self.candidates = {}
        self.identities = {}
        self.next_number = 1
        self.rows = {}
        self.stops = {}
        self.workers = set()

    def start(self):
        with self.lock:
            if self.db is not None:
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self.path, check_same_thread=False)
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            try:
                # 显式开启事务，让建表、加列和补号能一起回滚。
                db.execute('BEGIN IMMEDIATE')
                db.execute("""CREATE TABLE IF NOT EXISTS sessions (
                    key TEXT PRIMARY KEY, runtime TEXT NOT NULL, home TEXT NOT NULL,
                    sid TEXT NOT NULL, root TEXT NOT NULL, updated REAL, archived INTEGER,
                    inputs INTEGER DEFAULT 0, replies INTEGER DEFAULT 0, status TEXT, task TEXT,
                    file_id TEXT, offset INTEGER, witness TEXT, UNIQUE(runtime, home, sid))""")
                columns = {row['name'] for row in db.execute('PRAGMA table_info(sessions)')}
                if 'custom_name' not in columns:
                    db.execute('ALTER TABLE sessions ADD COLUMN custom_name TEXT')
                if 'number' not in columns:
                    db.execute("""ALTER TABLE sessions ADD COLUMN number INTEGER NOT NULL DEFAULT 1
                                  CHECK(typeof(number)='integer' AND number>0)""")
                    keys = db.execute('SELECT key FROM sessions ORDER BY key').fetchall()
                    db.executemany('UPDATE sessions SET number=? WHERE key=?',
                                   enumerate((row['key'] for row in keys), 1))
                if 'project' not in columns:
                    # 导入时解析一次的所属项目，旧库按已存 root 回填，之后不再重算。
                    db.execute('ALTER TABLE sessions ADD COLUMN project TEXT')
                    db.executemany('UPDATE sessions SET project=? WHERE key=?',
                                   ((str(desktop_observer.project_path(native_path(row['root']))), row['key'])
                                    for row in db.execute('SELECT key, root FROM sessions').fetchall()))
                db.execute('CREATE UNIQUE INDEX IF NOT EXISTS session_number ON sessions(number)')
                saved = db.execute("""SELECT key, runtime, home, sid, root, updated, archived,
                                   inputs, replies, number, custom_name, project FROM sessions""").fetchall()
                local_pairs.setup(db)
                local_pairs.migrate(db, self.path)
                device_pairs.setup(db)
                db.commit()
            except Exception:
                db.close()
                raise
            self.db = db
            self.next_number = max((row['number'] for row in saved), default=0) + 1
            for row in saved:
                self.identities[_identity(row)] = row['key'], row['number']
                self._watch(dict(row, native_title=None, title_stale=False))

    def close(self):
        with self.lock:
            if self.db is None:
                return
            for stop in self.stops.values():
                stop.set()
            self.stops.clear()
            self.rows.clear()
            self.candidates.clear()
            self.identities.clear()
            self.db.close()
            self.db = None
            workers = list(self.workers)
        # 不强制中断文件系统调用，迟到的任务已失去提交权限。
        deadline = monotonic() + .5
        for worker in workers:
            worker.join(max(0, deadline - monotonic()))

    def discover(self):
        candidates = desktop_observer.discover()
        with self.lock:
            if self.db is None:
                raise RuntimeError('Monitor closed')
            self.candidates.clear()
            for row in candidates:
                identity = _identity(row)
                if identity not in self.identities:
                    self.identities[identity] = uuid4().hex, self.next_number
                    self.next_number += 1
                key, number = self.identities[identity]
                bound = self.rows.get(key)
                candidate = dict(row, key=key, home=identity[1], number=number, custom_name=None)
                if bound:
                    candidate['custom_name'] = bound['custom_name']
                    if bound['status'] != 'waiting':
                        candidate.update(native_title=bound['native_title'], title_stale=bound['title_stale'])
                self.candidates[key] = candidate
            return [_public(row) for row in self.candidates.values()]

    def add(self, key):
        with self.lock:
            if key in self.rows:
                return _public(self.rows[key])
            row = self.candidates[key]
            with self.db:
                self.db.execute("""INSERT INTO sessions (key, runtime, home, sid, root, updated, archived, number, project)
                                VALUES (:key, :runtime, :home, :sid, :root, :updated, :archived, :number, :project)""", row)
                local_pairs.migrate(self.db, self.path)
            self._watch(dict(row, inputs=0, replies=0))
            return _public(self.rows[key])

    def rename(self, key, name):
        if not isinstance(name, str) or ''.join(name.splitlines()) != name or len(name.strip()) > 80:
            raise ValueError
        name = name.strip() or None
        with self.lock:
            row = self.rows[key]
            with self.db:
                self.db.execute('UPDATE sessions SET custom_name=? WHERE key=?', (name, key))
            row['custom_name'] = name
            if key in self.candidates:
                self.candidates[key]['custom_name'] = name
            return _public(row)

    def remove(self, key):
        with self.lock:
            if key not in self.rows:
                return False
            with self.db:
                device_pairs.retire(self.db, key)
                self.db.execute('DELETE FROM sessions WHERE key=?', (key,))
            self.stops.pop(key).set()
            self.candidates.pop(key, None)
            row = self.rows.pop(key)
            self.identities[_identity(row)] = uuid4().hex, row['number']
            return True

    def snapshot(self):
        with self.lock:
            result = sorted((_public(row) for row in self.rows.values()), key=lambda row: -row['updated'])
            if result:
                counts = local_pairs.counts(self.db)
                for row in result:
                    if row['key'] in counts:
                        row['pair_count'] = counts[row['key']]
            return result

    def detail(self, key, version=''):
        with self.lock:
            row = self.rows[key]
            result = _public(row)
            if not version or version != row['version']:
                result['turns'] = [dict(turn) for turn in row['turns']]
            return result

    def _watch(self, row):
        key = row['key']
        if row['archived'] is not None:
            row['archived'] = bool(row['archived'])
        row.update(status='waiting', reason='', version='', task='unknown', turns=[])
        self.rows[key] = row
        stop = self.stops[key] = Event()
        worker = Thread(target=self._poll, args=(row, stop), daemon=True)
        self.workers.add(worker)
        worker.start()

    def _poll(self, binding, stop):
        cache = {}
        key = binding['key']
        previous_project_state = None
        try:
            while not stop.is_set():
                project_state = 'unknown'
                try:
                    result = desktop_observer.read_session(binding, cache, stop=stop)
                    with self.lock:
                        if self.stops.get(key) is not stop:
                            return
                        paired = self.db.execute('SELECT 1 FROM device_bindings WHERE key=?', (key,)).fetchone()
                        verify = self.device_enabled or paired
                    if verify and result['status'] == 'ready' and binding['runtime'] in ('codex', 'dsh'):
                        # 本机分组沿用导入值。跨机另核实当前归属，读不到工作树标记时只暂停。
                        root = native_path(binding['root'])
                        actual = desktop_observer.project_path(root)
                        if actual == native_path(binding['project']):
                            project_state = 'verified'
                        elif actual != root:
                            project_state = 'changed'
                    elif paired and result['status'] in ('invalid', 'missing'):
                        # 解析失败本身不能撤权。锁外复核原生索引和记录头，只认唯一匹配的新根目录。
                        matches = [r for r in desktop_observer.discover() if _identity(r) == _identity(binding)]
                        if len(matches) == 1 and native_path(matches[0]['root']) != native_path(binding['root']):
                            project_state = 'changed'
                except Exception:
                    # 原生异常可能携带正文，禁止把异常详情写入日志或索引。
                    cache.clear()
                    result = dict(status='unavailable', reason='原生记录暂不可读', turns=[])
                with self.lock:
                    # 每次绑定独占停止事件，解除再导入或重新启动时拒绝旧结果。
                    if self.stops.get(key) is not stop:
                        return
                    row = self.rows[key]
                    updated = dict(row, task='unknown', version='', archived=None, cursor={})
                    updated.update((field, result[field]) for field in NATIVE_FIELDS if field in result)
                    delay = RETRY_INTERVAL if updated['archived'] or updated['status'] != 'ready' else INTERVAL
                    if updated != row or project_state != previous_project_state:
                        try:
                            self._save(updated, project_state=project_state)
                            previous_project_state = project_state
                        except sqlite3.Error:
                            delay = RETRY_INTERVAL
                            updated.update(status='unavailable', reason='本地索引暂不可写',
                                           task='unknown', turns=[], version='')
                        self.rows[key] = updated
                stop.wait(delay)
        finally:
            with self.lock:
                self.workers.discard(current_thread())

    def _save(self, row, *, project_state='unknown'):
        cursor = row['cursor']
        key = row['key']
        with self.db:
            if row['archived'] is True or project_state == 'changed' or row['project'] != self.rows[key]['project']:
                device_pairs.retire(self.db, key)
            elif project_state == 'verified':
                self.db.execute('INSERT OR IGNORE INTO device_verified_projects VALUES (?)', (key,))
            else:
                self.db.execute('DELETE FROM device_verified_projects WHERE key=?', (key,))
            self.db.execute("""UPDATE sessions SET updated=?, archived=?, inputs=?, replies=?,
                            status=?, task=?, file_id=?, offset=?, witness=? WHERE key=?""",
                            (row['updated'], row['archived'], row['inputs'], row['replies'],
                             row['status'], row['task'], cursor.get('file_id'), cursor.get('offset'),
                             cursor.get('witness'), key))
