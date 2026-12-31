"""只在临时目录中验证桌面候选的身份和归档迁移。"""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from unittest.mock import patch

from link import desktop_observer as observer
from tests.test_transcript import DesktopFiles, SID, OTHER, lines, event, dsh_event, zstd, texts


class DesktopObserverTest(DesktopFiles):
    def test_index_title_priority_and_rename(self):
        self.codex()
        self.file.write_bytes(lines(self.header, event('user_message', message='private')))
        self.db.execute("ALTER TABLE threads ADD preview DEFAULT 'private'")
        self.db.execute("ALTER TABLE threads ADD first_user_message DEFAULT 'private'")
        self.db.commit()
        self.assertIsNone(self.read()['native_title'])
        self.db.execute("ALTER TABLE threads ADD title DEFAULT '原名'")
        self.assertEqual(observer.discover()[0]['native_title'], '原名')
        self.db.execute("ALTER TABLE threads ADD name DEFAULT ' 名称 '")
        self.assertEqual(self.read()['native_title'], '名称')
        for name, title, expected in [(' ', '新标题', '新标题'), (None, None, None), ('名称', '', '名称')]:
            self.db.execute('UPDATE threads SET name=?, title=?', (name, title))
            self.db.commit()
            result = self.read()
            self.assertEqual(result['native_title'], expected)
            self.assertFalse(result['title_stale'])
            self.assertEqual(observer.discover()[0]['native_title'], expected)

    def _title_fixture(self):
        self.dsh()
        self.header.update(createdAt=123)
        self.file.write_bytes(zstd.compress(lines(self.header, dsh_event('session/title', 2, title='旧名'))))
        path = self.home / 'storages/session_projcache/one' / (self.header['id'] + '.json')
        path.parent.mkdir(parents=True)
        identity = dict(cwd=self.cwd, createdAt=123, formatVersion=4)
        return path, identity

    def test_clear_survives_denied_and_missing_record(self):
        path, identity = self._title_fixture()
        record = dict(identity=identity, rows=dict(title=dict(ver=1, seq=5, val=None)))
        path.write_bytes(lines(dict(version=7, record=record)))
        self.assertIsNone(self.read()['native_title'])
        with patch('link.transcript.load', side_effect=PermissionError):
            self.assertEqual(self.read()['status'], 'denied')
        path.unlink()
        self.assertIsNone(self.read()['native_title'])
        saved = self.file.rename(self.file.with_suffix('.bak'))
        missing = self.read()
        self.assertEqual(missing['status'], 'missing')
        self.assertIsNone(missing['native_title'])
        self.assertEqual(missing['turns'], [])
        saved.rename(self.file)
        self.assertIsNone(self.read()['native_title'])
        self.header.update(createdAt=456)
        self.file.write_bytes(zstd.compress(lines(self.header, dsh_event('session/title', 2, title='另一会话'))))
        self.assertEqual(self.read()['native_title'], '另一会话')

    def test_projection_conflict_then_denied_does_not_restore_event(self):
        path, identity = self._title_fixture()
        identity.update(createdAt=456)
        record = dict(identity=identity, rows=dict(title=dict(ver=1, seq=5, val='其他')))
        path.write_bytes(lines(dict(version=7, record=record)))
        self.assertIsNone(self.read()['native_title'])
        with patch('link.desktop_observer._projection', side_effect=PermissionError):
            self.assertIsNone(self.read()['native_title'])

    def test_new_clear_event_overrides_stale_projection(self):
        path, identity = self._title_fixture()
        record = dict(identity=identity, rows=dict(title=dict(ver=1, seq=3, val='原名')))
        path.write_bytes(lines(dict(version=7, record=record)))
        self.assertEqual(self.read()['native_title'], '原名')
        with self.file.open('ab') as stream:
            stream.write(zstd.compress(lines(dsh_event('session/title', 4, title=None))))
        with patch('link.desktop_observer._projection', side_effect=PermissionError):
            result = self.read()
            self.assertIsNone(result['native_title'])
            self.assertFalse(result['title_stale'])
        self.file.write_bytes(zstd.compress(lines(self.header)))
        self.assertIsNone(self.read()['native_title'])

    def test_projection_identity_conflicts_and_io(self):
        path, identity = self._title_fixture()
        title = dict(ver=1, seq=3, val='原名')
        record = dict(identity=identity, rows=dict(title=title, preview='private'))

        def save(version=7):
            path.write_bytes(lines(dict(version=version, record=record)))

        save()
        self.assertEqual(observer.discover()[0]['native_title'], '原名')
        result = self.read()
        self.assertEqual(result['native_title'], '原名')
        with patch('link.desktop_observer._projection', side_effect=PermissionError):
            stale = self.read()
            self.assertTrue(stale['title_stale'])
            self.assertEqual(stale['native_title'], '原名')
        title.update(seq=4, val='新名')
        save()
        self.assertEqual(self.read()['version'], result['version'])
        self.assertEqual(self.read()['native_title'], '新名')
        duplicate = path.parent.parent / 'two' / path.name
        duplicate.parent.mkdir()
        duplicate.write_bytes(path.read_bytes())
        self.assertIsNone(self.read()['native_title'])
        self.assertIsNone(observer.discover()[0]['native_title'])
        duplicate.unlink()
        for changes in [dict(cwd=str(self.home)), dict(createdAt=1), dict(formatVersion=3)]:
            record['identity'] = dict(identity, **changes)
            save()
            self.assertIsNone(self.read()['native_title'])
        record['identity'] = identity
        save(8)
        self.assertIsNone(self.read()['native_title'])
        title.update(seq=5, val=None)
        save()
        self.assertIsNone(self.read()['native_title'])
        path.unlink()
        self.assertIsNone(self.read()['native_title'])
        save()
        with self.file.open('ab') as stream:
            stream.write(zstd.compress(lines(dsh_event('session/title', 6, title='事件'))))
        self.assertEqual(self.read()['native_title'], '事件')

    def test_stale_thread_title_is_scoped_to_verified_identity(self):
        self.codex()
        self.file.write_bytes(lines(self.header))
        self.db.execute("ALTER TABLE threads ADD name DEFAULT '原名'")
        self.assertEqual(self.read()['native_title'], '原名')
        with patch('link.desktop_observer._threads', side_effect=PermissionError):
            for _ in range(2):
                result = self.read()
                self.assertTrue(result['title_stale'])
                self.assertEqual(result['native_title'], '原名')
            self.cwd = str(self.home)
            self.assertIsNone(self.read()['native_title'])

    def test_desktop_rollout_has_instance_suffix(self):
        self.codex()
        path = self.file.with_stem(self.file.stem + '_' + OTHER)
        self.db.execute('UPDATE threads SET rollout_path=?', (str(path),))
        self.db.commit()
        path.write_bytes(lines(self.header))
        row, = observer.discover()
        self.assertEqual(row['sid'], SID)
        self.header['payload']['id'] = OTHER
        path.write_bytes(lines(self.header))
        self.assertEqual(observer.discover(), [])

    def test_discovery_without_body_and_archive_move(self):
        self.codex()
        self.file.write_bytes(lines(self.header) + b'invalid body\n')
        row, = observer.discover()
        self.assertEqual(set(row), {'home', 'sid', 'root', 'runtime', 'updated', 'archived',
                                    'native_title', 'title_stale', 'project'})
        self.assertEqual(row['project'], row['root'])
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

    def test_project_path_follows_linked_worktree_only(self):
        main = self.home / '主仓库' / 'shared'
        worktree = self.home / '.codex' / 'worktrees' / '1f33' / 'shared'
        worktree.mkdir(parents=True)
        git = worktree / '.git'
        forward = str(main).replace('\\', '/')
        for text, expected in [
            (f'gitdir: {forward}/.git/worktrees/wt1\n', main),
            (f'gitdir: {forward}/.git/worktrees/wt1\r\n', main),
            (f'gitdir: {forward}/.git/worktrees/wt1', main),
            (f'gitdir: ../../../../主仓库/shared/.git/worktrees/wt1\n', main),
            (f'gitdir: {forward}/.git/modules/sub\n', worktree),
            (f'gitdir: {forward}/worktrees/wt1\n', worktree),
            (f'gitdir: {forward}/.git/worktrees/wt1\nextra\n', worktree),
            ('', worktree),
            ('x' * 5000 + f'\ngitdir: {forward}/.git/worktrees/wt1\n', worktree),
        ]:
            git.write_bytes(text.encode('utf-8'))
            self.assertEqual(observer.project_path(worktree), expected, text[:40])
        git.write_bytes(b'\xff\xfe gitdir: x')
        self.assertEqual(observer.project_path(worktree), worktree)
        git.unlink()
        self.assertEqual(observer.project_path(worktree), worktree)
        git.mkdir()
        self.assertEqual(observer.project_path(worktree), worktree)
        git.rmdir()
        worktree.rmdir()
        self.assertEqual(observer.project_path(worktree), worktree)
        (main / '.git').mkdir(parents=True)
        self.assertEqual(observer.project_path(main / 'sub'), main / 'sub')

    def test_discover_reports_project(self):
        self.cwd = str(self.home / '.codex' / 'worktrees' / '1f33' / 'shared')
        Path(self.cwd).mkdir(parents=True)
        (Path(self.cwd) / '.git').write_text(
            'gitdir: %s\n' % str(self.home / 'main' / '.git' / 'worktrees' / 'wt1').replace('\\', '/'))
        self.codex()
        self.file.write_bytes(lines(self.header))
        row, = observer.discover()
        self.assertEqual(row['root'], self.cwd)
        self.assertEqual(row['project'], str(self.home / 'main'))

    def test_discover_skips_deleted_worktree_without_losing_session(self):
        worktree = self.home / 'worktrees' / 'c6eb' / 'shared'
        worktree.mkdir(parents=True)
        (worktree / '.git').write_text('gitdir: ../../../main/.git/worktrees/shared\n')
        self.cwd = str(worktree)
        self.codex()
        self.file.write_bytes(lines(self.header))
        row, = observer.discover()
        self.assertEqual(row['project'], str(self.home / 'main'))
        (worktree / '.git').unlink()
        self.assertEqual([r['sid'] for r in observer.discover()], [SID])
        worktree.rmdir()
        self.assertEqual(observer.discover(), [])
        self.assertEqual(observer.read_session(row, {})['status'], 'ready')
        worktree.mkdir()
        self.assertEqual([r['sid'] for r in observer.discover()], [SID])

    def test_discover_keeps_missing_ordinary_directory(self):
        self.cwd = str(self.home / 'projects' / 'worktrees' / 'c6eb' / 'shared')
        self.codex()
        self.file.write_bytes(lines(self.header))
        row, = observer.discover()
        self.assertEqual(row['root'], self.cwd)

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

    def test_zcode_candidate_reports_project(self):
        main = self.home / 'main'
        worktree = self.home / 'worktrees' / '14ee' / 'shared'
        worktree.mkdir(parents=True)
        (worktree / '.git').write_text(
            'gitdir: %s\n' % str(main / '.git' / 'worktrees' / 'wt').replace('\\', '/'))
        db = self.home / 'cli' / 'db' / 'db.sqlite'
        db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(db)) as con:
            con.execute("""CREATE TABLE session (id TEXT, directory TEXT, title TEXT, time_updated INTEGER,
                           time_archived INTEGER, parent_id TEXT, time_deleted INTEGER, task_type TEXT)""")
            con.execute("INSERT INTO session VALUES ('sess_1', ?, '标题', 5000, NULL, NULL, NULL, 'interactive')",
                        (str(worktree),))
            con.commit()
        row, = [r for r in observer.discover() if r['runtime'] == 'zcode']
        self.assertEqual(row['root'], str(worktree))
        self.assertEqual(row['project'], str(main))
        # 只剩空目录时仍可导入。
        (worktree / '.git').unlink()
        self.assertEqual([r['sid'] for r in observer.discover()], ['sess_1'])
        worktree.rmdir()
        self.assertEqual(observer.discover(), [])
