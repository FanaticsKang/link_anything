"""本机授权、共享会话和逐连接的对话隔离。"""
from contextlib import closing
import sqlite3
import time

from link import local_pairs
from link.desktop_monitor import DesktopMonitor
from link.ported import write_json
from tests.test_transcript import DesktopFiles, SID, OTHER, lines, zstd


class PairFiles(DesktopFiles):
    def setUp(self):
        super().setUp()
        self.codex()
        self.file.write_bytes(lines(self.header))
        second = self.file.with_name(self.file.name.replace(SID, OTHER))
        self.db.execute('INSERT INTO threads VALUES (?, ?, ?, ?, 0)', (OTHER, self.cwd, str(second), 'Codex Desktop'))
        self.db.commit()
        second.write_bytes(lines(dict(type='session_meta', payload=dict(id=OTHER, cwd=self.cwd))))
        self.dsh()
        self.file.write_bytes(zstd.compress(lines(self.header)))
        other = self.file.parent.with_name('session-' + OTHER) / self.file.name
        other.parent.mkdir()
        other.write_bytes(zstd.compress(lines(dict(self.header, id='session-' + OTHER))))
        self.archive = self.home / 'storages' / 'workspace.json'
        write_json(self.archive, dict(archivedSessionIds=[]))
        self.monitor = DesktopMonitor(self.home / 'desktop_observer')
        self.addCleanup(self.monitor.close)
        self.monitor.start()
        for row in self.monitor.discover():
            self.monitor.add(row['key'])
        for _ in range(150):
            rows = self.monitor.snapshot()
            if len(rows) == 4 and all(r['status'] == 'ready' and r['archived'] is False for r in rows):
                break
            time.sleep(.02)
        else:
            self.fail(str([(r['runtime'], r['status'], r['archived']) for r in rows]))
        keys = {r['sid']: r['key'] for r in rows}
        self.a, self.b = keys[SID], keys[OTHER]
        self.x, self.y = keys['session-' + SID], keys['session-' + OTHER]

    def add(self, source, *targets):
        return local_pairs.handle(self.monitor, 'pair_add', dict(codex=source, targets=list(targets)))

    def view(self, source=''):
        return local_pairs.handle(self.monitor, 'pair_state', dict(codex=source))

    def drop(self, uid):
        local_pairs.handle(self.monitor, 'pair_remove', dict(id=uid))


class LocalPairsTest(PairFiles):
    def test_shared_and_revoke(self):
        self.add(self.a, self.x, self.y)
        self.add(self.b, self.x, self.y)
        self.add(self.a, self.x)
        edges = self.view()['pairs']
        self.assertEqual(len(edges), 4)
        self.assertEqual(len({p['id'] for p in edges}), 4)
        self.assertEqual(self.view()['messages'], [])
        connection = next(p for p in edges if p['codex'] == self.a and p['dsh'] == self.x)
        self.monitor.rename(self.x, 'new')
        self.monitor.close()
        self.monitor.start()
        self.assertEqual([p['id'] for p in self.view()['pairs']], [p['id'] for p in edges])
        self.drop(connection['id'])
        self.assertEqual(len(self.view()['pairs']), 3)
        self.assertTrue(self.monitor.remove(self.y))
        self.assertEqual(len(self.view()['pairs']), 1)
        self.assertEqual(self.view()['pairs'][0]['codex'], self.b)

    def test_invalid_batch(self):
        for targets in [[], [self.x, self.b], [self.x, 'missing'], [self.x, self.x], [None]]:
            with self.assertRaises(ValueError):
                self.add(self.a, *targets)
        with self.assertRaises(ValueError):
            self.add(self.x, self.a)
        with self.monitor.lock:
            self.monitor.rows[self.x]['archived'] = True
        with self.assertRaises(ValueError):
            self.add(self.a, self.y, self.x)
        self.assertFalse(self.view()['pairs'])

    def test_legacy(self):
        old = self.monitor.path.parent / 'consultation' / 'dsh_plugin' / 'pair.json'
        write_json(old, dict(codex=SID, dsh='session-' + SID, key=self.x, root=self.cwd))
        self.monitor.close()
        self.monitor.start()
        self.assertEqual(self.monitor.db.execute('SELECT count(*) FROM local_pairs').fetchone()[0], 1)
        edge, = self.view()['pairs']
        self.assertEqual((edge['codex'], edge['dsh']), (self.a, self.x))
        self.drop(edge['id'])
        self.monitor.close()
        self.monitor.start()
        self.assertFalse(self.view()['pairs'])

    def test_plugin_upgrade_and_cursor(self):
        root = self.monitor.path.parent / 'consultation' / 'dsh_plugin'
        self.assertEqual(self.view()['plugin'], 'missing')
        root.mkdir(parents=True, exist_ok=True)
        entry = root / 'index.js'
        entry.write_text("const file = 'local.json';", encoding='utf-8')
        self.assertEqual(self.view()['plugin'], 'outdated')
        entry.write_text("const file = 'routes.json';", encoding='utf-8')
        self.assertFalse(self.view()['plugin'])
        self.add(self.a, self.x, self.y)
        old = self.view(self.a)
        def after(mark):
            return local_pairs.handle(self.monitor, 'pair_state', dict(codex=self.a, cursor=mark))
        self.assertNotIn('messages', after(old['cursor']))
        with closing(sqlite3.connect(self.monitor.path)) as db:
            for edge in old['pairs']:
                local_pairs.record(db, edge['id'], 'answered', [('answer', 'OK')])
        state = after(old['cursor'])
        self.assertEqual(len(state['messages']), 2)
        self.drop(old['pairs'][0]['id'])
        self.assertEqual(len(after(state['cursor'])['messages']), 1)

    def test_history(self):
        self.add(self.a, self.x, self.y)
        self.add(self.b, self.x)
        edges = self.view()['pairs']
        with closing(sqlite3.connect(self.monitor.path)) as db:
            for i in range(202):
                local_pairs.record(db, edges[0]['id'], 'question', [('ask', str(i))])
            local_pairs.record(db, edges[1]['id'], 'answered', [('answer', 'hello')])
            local_pairs.record(db, edges[2]['id'], 'answered', [('answer', 'secret')])
            self.assertEqual(self.view(self.a)['messages'][0]['body'], '2')
            self.assertEqual(len(self.view(self.a)['messages']), 201)
            self.assertEqual([r['body'] for r in self.view(self.b)['messages']], ['secret'])
            self.drop(edges[0]['id'])
            self.assertFalse(local_pairs.record(db, edges[0]['id'], 'answered', [('answer', 'late')]))
            self.assertEqual([r['body'] for r in self.view(self.a)['messages']], ['hello'])
