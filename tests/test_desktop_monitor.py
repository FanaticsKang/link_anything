"""使用临时原生记录检查后台监控、存储边界和解除竞态。"""
from contextlib import closing
import json
import sqlite3
from threading import Event
import time
from unittest.mock import patch

from link import desktop_observer
from link.desktop_monitor import DesktopMonitor
from link.transcript import TranscriptDecoder
from tests.test_transcript import DesktopFiles, SID, lines, event, dsh_event, texts, zstd


def append(path, data):
    with path.open('ab') as stream:
        stream.write(data)


class DesktopMonitorTest(DesktopFiles):
    def setUp(self):
        super().setUp()
        self.codex()
        self.codex_path = self.file
        self.file.write_bytes(lines(self.header))
        self.dsh()
        self.file.write_bytes(zstd.compress(lines(self.header)))
        self.data = self.home / 'la'
        self.index = self.data / 'desktop_monitor.sqlite3'
        self.start_monitor()
        candidates = self.monitor.discover()
        self.assertNotIn('home', json.dumps(candidates))
        keys = {row['runtime']: row['key'] for row in candidates}
        self.first, self.second = keys['codex'], keys['dsh']

    def start_monitor(self):
        self.monitor = DesktopMonitor(self.data)
        self.monitor.start()
        self.addCleanup(self.monitor.close)

    def wait_for(self, key, **expected):
        end = time.monotonic() + 2
        while time.monotonic() < end:
            row = self.monitor.detail(key)
            if all(row[k] == v for k, v in expected.items()):
                return row
            time.sleep(.02)
        self.fail(str(row))

    def counts(self):
        with closing(sqlite3.connect(self.index)) as db:
            return sorted(db.execute('SELECT runtime, inputs, replies FROM sessions').fetchall())

    def test_without_device_pairing_does_not_check_projects_each_poll(self):
        with patch('link.desktop_monitor.INTERVAL', .03), patch.object(
                desktop_observer, 'project_path', wraps=desktop_observer.project_path) as project:
            for key in (self.first, self.second):
                self.monitor.add(key)
                self.wait_for(key, status='ready')
            time.sleep(.18)
            project.assert_not_called()

    def test_migration_rollback_and_order(self):
        self.monitor.close()
        worktree = self.home / 'worktrees' / 'wt'
        worktree.mkdir(parents=True)
        (worktree / '.git').write_text(
            'gitdir: %s\n' % str(self.home / 'main' / '.git' / 'worktrees' / 'wt').replace('\\', '/'))
        with closing(sqlite3.connect(self.index)) as db:
            db.executescript("""
                DROP TABLE sessions;
                CREATE TABLE sessions (
                    key TEXT PRIMARY KEY, runtime TEXT NOT NULL, home TEXT NOT NULL,
                    sid TEXT NOT NULL, root TEXT NOT NULL, updated REAL, archived INTEGER,
                    inputs INTEGER DEFAULT 0, replies INTEGER DEFAULT 0, status TEXT, task TEXT,
                    file_id TEXT, offset INTEGER, witness TEXT, UNIQUE(runtime, home, sid));
                CREATE TRIGGER fail BEFORE UPDATE ON sessions WHEN OLD.key='z'
                    BEGIN SELECT RAISE(ABORT, 'blocked'); END;
            """)
            db.executemany("""INSERT INTO sessions(key, runtime, home, sid, root, updated, inputs)
                              VALUES (?, 'codex', ?, ?, ?, 1, 7)""",
                           [(key, str(self.home), key, str(worktree if key == 'z' else self.home))
                            for key in ('z', 'a')])
            db.commit()
            with self.assertRaises(sqlite3.IntegrityError):
                self.monitor.start()
            self.assertEqual(len(db.execute('PRAGMA table_info(sessions)').fetchall()), 14)
            db.execute('DROP TRIGGER fail')
            self.monitor.start()
            self.assertIn('project', [row[1] for row in db.execute('PRAGMA table_info(sessions)')])
            self.assertEqual([tuple(row) for row in db.execute('SELECT key, project FROM sessions ORDER BY key')],
                             [('a', str(self.home)), ('z', str(self.home / 'main'))])
            rows = db.execute('SELECT key, number, inputs FROM sessions ORDER BY key').fetchall()
            self.assertEqual(rows, [('a', 1, 7), ('z', 2, 7)])
            self.assertGreater(min(row['number'] for row in self.monitor.discover()), 2)

    def test_project_persisted_after_worktree_removal(self):
        worktree = self.home / 'worktrees' / 'wt'
        worktree.mkdir(parents=True)
        (worktree / '.git').write_text(
            'gitdir: %s\n' % str(self.home / 'main' / '.git' / 'worktrees' / 'wt').replace('\\', '/'))
        self.cwd = str(worktree)
        self.db.execute('UPDATE threads SET cwd=?', (self.cwd,))
        self.db.commit()
        self.codex_path.write_bytes(lines(
            dict(type='session_meta', payload=dict(id=SID, cwd=self.cwd))))
        candidate = next(r for r in self.monitor.discover() if r['runtime'] == 'codex')
        self.assertEqual(candidate['project'], str(self.home / 'main'))
        added = self.monitor.add(candidate['key'])
        self.assertEqual((added['root'], added['project']), (str(worktree), str(self.home / 'main')))
        self.assertEqual(self.monitor.detail(candidate['key'])['project'], str(self.home / 'main'))
        (worktree / '.git').unlink()
        self.monitor.close()
        self.start_monitor()
        kept = next(r for r in self.monitor.snapshot() if r['key'] == candidate['key'])
        self.assertEqual(kept['project'], str(self.home / 'main'))

    def test_numbers_and_names(self):
        candidates = self.monitor.discover()
        numbers = {row['key']: row['number'] for row in candidates}
        self.assertEqual(sorted(numbers.values()), [1, 2])
        with patch.object(desktop_observer, 'discover', return_value=[]):
            self.assertEqual(self.monitor.discover(), [])
        self.assertEqual({r['key']: r['number'] for r in self.monitor.discover()}, numbers)
        self.assertEqual(self.counts(), [])
        name = '中文😀' * 26 + '名称'
        for key, number in numbers.items():
            with self.assertRaises(KeyError):
                self.monitor.rename(key, name)
            self.assertEqual(self.monitor.add(key)['display_name'], f'会话 {number}')
            self.assertEqual(self.monitor.rename(key, ' ' + name + ' ')['display_name'], name)
            for invalid in (name + '😀', 'a\nb', 'x\r', 'a\u2028b', None):
                with self.assertRaises(ValueError):
                    self.monitor.rename(key, invalid)
        self.monitor.close()
        self.start_monitor()
        for row in self.monitor.discover() + self.monitor.snapshot():
            self.assertEqual(row['custom_name'], name)
            self.assertEqual(row['number'], numbers[row['key']])
        self.monitor.remove(self.first)
        with self.assertRaises(KeyError):
            self.monitor.rename(self.first, name)
        fresh = next(r for r in self.monitor.discover() if r['runtime'] == 'codex')
        self.assertNotEqual(self.first, fresh['key'])
        self.assertFalse(fresh['custom_name'])

    def test_rename_during_read_and_restore(self):
        self.db.execute('ALTER TABLE threads ADD COLUMN title')
        self.db.execute("UPDATE threads SET title='private-title'")
        self.db.commit()
        started, release = Event(), Event()
        read = desktop_observer.read_session

        def delayed(binding, cache, *, stop):
            result = read(binding, cache, stop=stop)
            started.set()
            release.wait(3)
            return result

        with patch.object(desktop_observer, 'read_session', delayed), patch('link.desktop_monitor.INTERVAL', .05):
            self.monitor.add(self.first)
            self.assertTrue(started.wait(2))
            self.monitor.rename(self.first, '本地')
            release.set()
            self.wait_for(self.first, native_title='private-title', display_name='本地')
            self.db.execute("UPDATE threads SET title='private-new'")
            self.db.commit()
            self.wait_for(self.first, native_title='private-new', display_name='本地')
            row = self.monitor.rename(self.first, ' 　')
            self.assertEqual(row['display_name'], 'private-new')
            self.assertFalse(row['custom_name'])
            self.assertNotIn(b'private-', self.index.read_bytes())

    def test_background_append_restart_and_privacy(self):
        with self.assertNoLogs():
            for key in [self.first, self.second, self.first]:
                self.assertEqual(self.monitor.add(key)['key'], key)
                self.wait_for(key, status='ready')
            append(self.codex_path, lines(event('user_message', message='private-input')))
            append(self.file, zstd.compress(lines(dsh_event(
                'assistant/message', 1, message=dict(id='a', content='private-output')))))
            # 只读独立索引，验证没有页面查询时后台仍继续推进。
            end = time.monotonic() + 2
            expected = [('codex', 1, 0), ('dsh', 0, 1)]
            while time.monotonic() < end and self.counts() != expected:
                time.sleep(.02)
            self.assertEqual(self.counts(), expected)
            self.assertNotIn('private-', json.dumps(self.monitor.snapshot()))
            self.assertEqual(texts(self.monitor.detail(self.first)), [('user', 'private-input')])
            detail = self.monitor.detail(self.second)
            self.assertEqual(texts(detail), [('agent', 'private-output')])
            self.assertNotIn('turns', self.monitor.detail(self.second, detail['version']))
            self.monitor.close()
            append(self.codex_path, lines(event('agent_message', message='private-reply')))
            time.sleep(1.1)
            self.assertEqual(self.counts(), expected)
            self.start_monitor()
            row = self.wait_for(self.first, status='ready', inputs=1, replies=1)
            self.assertEqual(row['task'], 'unknown')
            self.assertEqual(len(texts(row)), 2)
            self.wait_for(self.second, status='ready', replies=1)
            for path in self.data.rglob('*'):
                if path.is_file():
                    self.assertNotIn(b'private-', path.read_bytes())

    def test_archive_move_missing_and_recovery(self):
        archive = self.home / 'archived_sessions' / self.codex_path.name
        archive.parent.mkdir()
        with patch('link.desktop_monitor.RETRY_INTERVAL', .05), patch('link.desktop_monitor.INTERVAL', .05):
            self.monitor.add(self.first)
            number = self.wait_for(self.first, status='ready', archived=False)['number']
            self.codex_path.rename(archive)
            self.db.execute('UPDATE threads SET archived=1')
            self.db.commit()
            self.wait_for(self.first, archived=True, number=number)
            self.monitor.remove(self.first)
            self.first = next(r['key'] for r in self.monitor.discover() if r['runtime'] == 'codex')
            self.monitor.add(self.first)
            self.wait_for(self.first, status='ready', archived=True)
            backup = archive.rename(self.home / 'backup')
            self.wait_for(self.first, status='missing', turns=[])
            backup.rename(self.codex_path)
            self.db.execute('UPDATE threads SET archived=0')
            self.db.commit()
            self.wait_for(self.first, status='ready', archived=False)

    def test_remove_during_initial_decode(self):
        append(self.codex_path, lines(event('user_message', message='example')) * 20)
        frame = zstd.compress(lines(dsh_event('user/message', 1, content='example')) * 20)
        append(self.file, frame * 20)
        original = TranscriptDecoder.append
        for key in (self.first, self.second):
            started, release = Event(), Event()
            decoded = []

            def delayed(decoder, record):
                original(decoder, record)
                decoded.append(record)
                if len(decoded) == 2:
                    started.set()
                    release.wait(3)

            with patch.object(TranscriptDecoder, 'append', delayed):
                self.monitor.add(key)
                self.assertTrue(started.wait(2))
                worker, = self.monitor.workers
                self.monitor.remove(key)
                release.set()
                worker.join(2)
                self.assertFalse(worker.is_alive())
                self.assertEqual(len(decoded), 2)
                self.assertEqual(self.counts(), [])

    def test_isolation_and_reimport_during_delayed_read(self):
        with self.assertRaises(KeyError):
            self.monitor.add(str(self.file))
        with self.assertRaises(KeyError):
            self.monitor.detail(self.first)
        read = desktop_observer.read_session
        started, release, finished = Event(), Event(), Event()

        def delayed(binding, cache, *, stop):
            result = read(binding, cache, stop=stop)
            if binding['runtime'] == 'codex' and not started.is_set():
                started.set()
                release.wait(5)
                finished.set()
            return result

        with patch.object(desktop_observer, 'read_session', delayed):
            self.addCleanup(release.set)
            self.monitor.add(self.first)
            self.assertTrue(started.wait(2))
            self.monitor.add(self.second)
            self.wait_for(self.second, status='ready')
            self.monitor.remove(self.first)
            self.assertEqual(self.counts(), [('dsh', 0, 0)])
            with self.assertRaises(KeyError):
                self.monitor.detail(self.first)
            append(self.codex_path, lines(event('user_message', message='new')))
            old_key = self.first
            self.first = next(r['key'] for r in self.monitor.discover() if r['runtime'] == 'codex')
            self.assertNotEqual(old_key, self.first)
            self.monitor.add(self.first)
            self.assertFalse(self.monitor.remove(old_key))
            self.wait_for(self.first, inputs=1)
            release.set()
            self.assertTrue(finished.wait(1))
            self.monitor.close()
            self.assertEqual(self.counts(), [('codex', 1, 0), ('dsh', 0, 0)])

    def test_close_does_not_wait_for_blocked_reader(self):
        started, release = Event(), Event()
        read = desktop_observer.read_session

        def delayed(binding, cache, *, stop):
            result = read(binding, cache, stop=stop)
            started.set()
            release.wait(4)
            return result

        with patch.object(desktop_observer, 'read_session', delayed):
            self.monitor.add(self.first)
            self.assertTrue(started.wait(2))
            try:
                start = time.monotonic()
                self.monitor.close()
                self.assertLess(time.monotonic() - start, 2)
            finally:
                release.set()
