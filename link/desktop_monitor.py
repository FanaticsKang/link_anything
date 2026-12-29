"""托盘持有的本地会话监控。原生读取在各自的线程完成，索引和快照同步更新。"""
import os
from pathlib import Path
import sqlite3
from threading import Event, Lock, Thread, current_thread
from time import monotonic
from uuid import uuid4

from link import desktop_observer

INTERVAL = 1
RETRY_INTERVAL = 10


def _identity(row):
    return row['runtime'], os.path.normcase(row['home']), row['sid']


def _public(row):
    return {key: value for key, value in row.items() if key not in ('home', 'turns', 'cursor')}


class DesktopMonitor:
    def __init__(self, data_root):
        self.path = Path(data_root) / 'desktop_monitor.sqlite3'
        self.lock = Lock()
        self.db = None
        self.candidates = {}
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
            try:
                db.execute("""CREATE TABLE IF NOT EXISTS sessions (
                    key TEXT PRIMARY KEY, runtime TEXT NOT NULL, home TEXT NOT NULL,
                    sid TEXT NOT NULL, root TEXT NOT NULL, updated REAL, archived INTEGER,
                    inputs INTEGER DEFAULT 0, replies INTEGER DEFAULT 0, status TEXT, task TEXT,
                    file_id TEXT, offset INTEGER, witness TEXT, UNIQUE(runtime, home, sid))""")
                saved = db.execute("""SELECT key, runtime, home, sid, root, updated,
                                   archived, inputs, replies FROM sessions""").fetchall()
            except Exception:
                db.close()
                raise
            self.db = db
            for row in saved:
                self._watch(dict(row))

    def close(self):
        with self.lock:
            if self.db is None:
                return
            for stop in self.stops.values():
                stop.set()
            self.stops.clear()
            self.rows.clear()
            self.candidates.clear()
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
            keys = {_identity(row): key for key, row in {**self.candidates, **self.rows}.items()}
            self.candidates.clear()
            for row in candidates:
                key = keys.setdefault(_identity(row), uuid4().hex)
                self.candidates[key] = dict(row, key=key, home=os.path.normcase(row['home']))
            return [_public(row) for row in self.candidates.values()]

    def add(self, key):
        with self.lock:
            if key in self.rows:
                return _public(self.rows[key])
            row = self.candidates[key]
            with self.db:
                self.db.execute("""INSERT INTO sessions (key, runtime, home, sid, root, updated, archived)
                                VALUES (:key, :runtime, :home, :sid, :root, :updated, :archived)""", row)
            self._watch(dict(row, inputs=0, replies=0))
            return _public(self.rows[key])

    def remove(self, key):
        with self.lock:
            if key not in self.rows:
                return False
            with self.db:
                self.db.execute('DELETE FROM sessions WHERE key=?', (key,))
            self.stops.pop(key).set()
            self.candidates.pop(key, None)
            del self.rows[key]
            return True

    def snapshot(self):
        with self.lock:
            return sorted((_public(row) for row in self.rows.values()), key=lambda row: -row['updated'])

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
        try:
            while not stop.is_set():
                try:
                    result = desktop_observer.read_session(binding, cache, stop=stop)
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
                    updated.update(result)
                    delay = RETRY_INTERVAL if updated['archived'] or updated['status'] != 'ready' else INTERVAL
                    if updated != row:
                        try:
                            self._save(updated)
                        except sqlite3.Error:
                            delay = RETRY_INTERVAL
                            updated.update(status='unavailable', reason='本地索引暂不可写',
                                           task='unknown', turns=[], version='')
                        self.rows[key] = updated
                stop.wait(delay)
        finally:
            with self.lock:
                self.workers.discard(current_thread())

    def _save(self, row):
        cursor = row['cursor']
        with self.db:
            self.db.execute("""UPDATE sessions SET updated=?, archived=?, inputs=?, replies=?,
                            status=?, task=?, file_id=?, offset=?, witness=? WHERE key=?""",
                            (row['updated'], row['archived'], row['inputs'], row['replies'],
                             row['status'], row['task'], cursor.get('file_id'), cursor.get('offset'),
                             cursor.get('witness'), row['key']))
