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
from tests.test_transcript import DesktopFiles, lines, event, dsh_event, texts, zstd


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
            self.wait_for(self.first, status='ready', archived=False)
            self.codex_path.rename(archive)
            self.db.execute('UPDATE threads SET archived=1')
            self.db.commit()
            self.wait_for(self.first, archived=True)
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
