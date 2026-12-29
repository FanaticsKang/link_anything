"""只在临时目录中验证桌面候选的身份和归档迁移。"""
import json
import os
from unittest.mock import patch

from link import desktop_observer as observer
from tests.test_transcript import DesktopFiles, SID, OTHER, lines, event, zstd, texts


class DesktopObserverTest(DesktopFiles):
    def test_discovery_without_body_and_archive_move(self):
        self.codex()
        self.file.write_bytes(lines(self.header) + b'invalid body\n')
        row, = observer.discover()
        self.assertEqual(set(row), {'home', 'sid', 'root', 'runtime', 'updated', 'archived'})
        self.assertFalse(row['archived'])
        self.file.write_bytes(lines(self.header, event('user_message', message='private')))
        cache = {}
        self.assertEqual(texts(observer.read_session(row, cache)), [('user', 'private')])
        archive = self.home / 'archived_sessions' / self.file.name
        archive.parent.mkdir()
        self.file.rename(archive)
        self.db.execute('UPDATE threads SET archived=1')
        self.db.commit()
        self.assertTrue(observer.discover()[0]['archived'])
        self.assertTrue(observer.read_session(row, cache)['archived'])
        archive.unlink()
        self.assertEqual(observer.read_session(row, cache)['status'], 'missing')

    def test_binding_uses_original_home(self):
        self.codex()
        self.file.write_bytes(lines(self.header, event('user_message', message='one')))
        first, = observer.discover()
        self.home = self.home / 'other'
        with patch.dict(os.environ, CODEX_HOME=str(self.home)):
            self.codex()
            self.file.write_bytes(lines(self.header, event('user_message', message='two')))
            second, = observer.discover()
            cache = {}
            for row, answer in [(second, 'two'), (first, 'one')]:
                self.assertEqual(texts(observer.read_session(row, cache)), [('user', answer)])

    def test_wrong_identity_subagent_and_unsafe_path(self):
        self.codex()
        self.file.write_bytes(lines(self.header))
        row, = observer.discover()
        for fields in [dict(id=OTHER), dict(source=dict(subagent={})), dict(cwd=str(self.home))]:
            self.file.write_bytes(lines(dict(type='session_meta', payload={**self.header['payload'], **fields})))
            self.assertFalse(observer.discover())
            self.assertEqual(observer.read_session(row, {})['status'], 'invalid')
        self.file.write_bytes(lines(self.header))
        outside = self.home / self.file.name
        self.file.rename(outside)
        self.db.execute('UPDATE threads SET rollout_path=?', (str(outside),))
        self.db.commit()
        self.assertFalse(observer.discover())

    def test_dsh_archive_and_metadata(self):
        self.dsh()
        self.file.write_bytes(zstd.compress(lines(self.header) + b'invalid body\n'))
        workspace = self.home / 'storages' / 'workspace.json'
        workspace.parent.mkdir()
        for value, expected in [(None, None), (['session-' + SID], True), ([], False), ('bad', None)]:
            workspace.write_text(json.dumps(dict(archivedSessionIds=value)), encoding='utf8')
            row, = observer.discover()
            self.assertIs(row['archived'], expected)
        for fields in [dict(version=5), dict(version=3), dict(delegationDepth=1), dict(origin='subagent')]:
            self.file.write_bytes(zstd.compress(lines(dict(self.header, **fields))))
            self.assertFalse(observer.discover())

    def test_hardlink_and_read_error(self):
        self.codex()
        self.file.write_bytes(lines(self.header))
        row, = observer.discover()
        with patch('link.transcript.load', side_effect=PermissionError):
            self.assertEqual(observer.read_session(row, {})['status'], 'denied')
        os.link(self.file, self.home / 'other')
        self.assertEqual(observer.read_session(row, {})['status'], 'invalid')
        self.assertFalse(observer.discover())

    def test_dsh_archive_recheck_and_recovery(self):
        self.dsh()
        self.file.write_bytes(zstd.compress(lines(self.header)))
        row, = observer.discover()
        cache = {}
        self.assertEqual(row['root'], self.cwd)
        self.assertIsNone(observer.read_session(row, cache)['archived'])
        workspace = self.home / 'storages' / 'workspace.json'
        workspace.parent.mkdir()
        for ids in [[row['sid'], 'legacy'], []]:
            workspace.write_text(json.dumps({'global': {'archivedSessionIds': ids}}), encoding='utf8')
            self.assertIs(observer.read_session(row, cache)['archived'], bool(ids))
        self.file.write_bytes(b'broken frame')
        self.assertEqual(observer.read_session(row, cache)['status'], 'invalid')
        self.file.write_bytes(zstd.compress(lines(self.header)))
        self.assertEqual(observer.read_session(row, cache)['status'], 'ready')

    def test_dsh_distinct_native_ids(self):
        self.dsh()
        legacy = self.file.parent.parent / SID / self.file.name
        legacy.parent.mkdir()
        legacy.write_bytes(zstd.compress(lines(dict(self.header, id=SID))))
        self.file.write_bytes(zstd.compress(lines(self.header)))
        workspace = self.home / 'storages' / 'workspace.json'
        workspace.parent.mkdir()
        workspace.write_text(json.dumps({'global': {'archivedSessionIds': [SID]}}), encoding='utf8')
        rows = observer.discover()
        self.assertEqual({r['sid']: r['archived'] for r in rows}, {SID: True, 'session-' + SID: False})
        for row in rows:
            self.assertEqual(observer.read_session(row, {})['archived'], row['sid'] == SID)
