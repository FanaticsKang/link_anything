"""跨电脑配对在监控事务中的绑定、逐会话策略、历史和撤销。"""
import json
import sqlite3
import time
from unittest.mock import patch

from link import device_pairs
from link.desktop_monitor import DesktopMonitor
from link.ported import write_json
from tests.test_local_pairs import PairFiles
from tests.test_transcript import OTHER, SID, lines

SCOPE = ('https://center.test', 'user', 'desktop')
OTHER_SITE = ('https://other.test', 'user', 'desktop')


def pair(card, uid='p1'):
    return dict(pair_id=uid, revision='rev-' + uid,
                left=dict(device_id='peer', agent_id='agent-' + uid),
                right=dict(device_id=card['device_id'], agent_id=card['agent_id']))


def message(edge, uid='m'):
    return dict(pair_id=edge['pair_id'], revision=edge['revision'], message_id=uid, event_id=uid,
                source=edge['left'], target=edge['right'], kind='message', body='body-' + uid,
                turn_id='turn', expires_at=123, source_instance='remote', target_instance='local')


class DevicePairsTest(PairFiles):
    def setUp(self):
        self.enterContext(patch.object(DesktopMonitor, 'device_enabled', True))
        super().setUp()

    def card(self, key, scope=SCOPE, **fields):
        with self.monitor.lock, self.monitor.db as db:
            row = dict(self.monitor.rows[key], **fields)
            result, = device_pairs.cards(db, scope, {key: row})
            return result

    def wait_for(self, key, **fields):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            row = self.monitor.detail(key)
            if all(row[k] == value for k, value in fields.items()):
                return
            time.sleep(.02)
        self.fail(str(fields))

    def test_one_policy_per_destination(self):
        original = self.card(self.x)
        first, second = pair(original), pair(original, 'p2')
        with self.monitor.lock, self.monitor.db as db:
            device_pairs.sync(db, SCOPE, [first, second])
            updated = device_pairs.set_policy(db, SCOPE, self.x, original['card_revision'], 'allow')
            self.assertNotEqual(updated, original['card_revision'])
            with self.assertRaises(ValueError):
                device_pairs.set_policy(db, SCOPE, self.x, original['card_revision'], 'deny')
            with self.assertRaises(ValueError):
                device_pairs.set_policy(db, SCOPE, self.x, updated, 'unknown')
            self.assertEqual([row['policy'] for row in device_pairs.connections(db, SCOPE)], ['allow'] * 2)
        self.monitor.close()
        self.monitor.start()
        self.wait_for(self.x, status='ready')
        self.wait_for(self.a, status='ready')
        restored = self.card(self.x)
        self.assertEqual((restored['agent_id'], restored['card_revision']), (original['agent_id'], updated))
        policy_2c, policy_2d = restored['policy'], self.card(self.a)['policy']
        self.assertEqual((policy_2c, policy_2d), ('allow', 'confirm'))
        for scope in (OTHER_SITE, (SCOPE[0], 'other', SCOPE[2]), (SCOPE[0], SCOPE[1], 'another')):
            other = self.card(self.x, scope)
            self.assertNotEqual(other['agent_id'], original['agent_id'])
            self.assertEqual(other['policy'], 'confirm')
        self.monitor.rename(self.x, '新名称')
        renamed = self.card(self.x)
        self.assertEqual((renamed['agent_id'], renamed['policy']), (original['agent_id'], 'allow'))
        self.assertNotEqual(renamed['card_revision'], updated)

    def test_card_never_exports_native_identity_or_unverified_capability(self):
        card = self.card(self.a, native_title='Review ' + self.cwd, turns=[dict(text='secret')])
        self.assertEqual(card.keys(), {'device_id', 'agent_id', 'runtime', 'name', 'project_label',
                                      'short_id', 'state', 'capabilities', 'policy', 'card_revision'})
        self.assertEqual(card['project_label'], 'test 项目')
        self.assertEqual(card['state'], 'unavailable')
        self.assertEqual(card['capabilities'], dict(identify=False, read=False, execute=False))
        for text in (self.a, SID, str(self.home), 'secret'):
            self.assertNotIn(text, json.dumps(card, ensure_ascii=False).replace('\\\\', '\\'))
        caps = dict(identify=True, read=True, execute=False)
        busy = self.card(self.a, state='busy', capabilities=dict(caps, extra='secret'))
        self.assertEqual((busy['state'], busy['capabilities']), ('busy', caps))
        unavailable = self.card(self.a, status='missing', archived=None, state='idle', capabilities=caps)
        self.assertEqual(unavailable['agent_id'], card['agent_id'])
        self.assertEqual(unavailable['state'], 'unavailable')
        self.assertFalse(any(unavailable['capabilities'].values()))

    def test_card_hides_other_codex_and_dsh_session_ids(self):
        for key, title in ((self.a, '参考 ' + OTHER), (self.x, 'DSH session-' + OTHER.upper())):
            with self.subTest(title=title):
                card = self.card(key, native_title=title)
                self.assertEqual(card['name'], '会话 ' + str(self.monitor.detail(key)['number']))

    def test_history_is_bounded_but_replay_stays_rejected(self):
        card = self.card(self.x)
        first, second = pair(card), pair(card, 'p2')
        with self.monitor.lock, self.monitor.db as db:
            device_pairs.sync(db, SCOPE, [first, second])
            for index in range(201):
                self.assertTrue(device_pairs.record(db, SCOPE, message(first, str(index))))
            self.assertTrue(device_pairs.record(db, SCOPE, message(second, '0')))
            history = db.execute("SELECT body FROM device_messages WHERE pair_id='p1' ORDER BY seq").fetchall()
            self.assertEqual(len(history), 200)
            self.assertEqual((history[0][0], history[-1][0]), ('body-1', 'body-200'))
        self.monitor.close()
        self.monitor.start()
        self.wait_for(self.x, status='ready')
        with self.monitor.lock, self.monitor.db as db:
            self.assertFalse(device_pairs.record(db, SCOPE, message(first, '0')))
            self.assertFalse(device_pairs.record(db, SCOPE, dict(message(first, '0'), event_id='new')))
            self.assertFalse(device_pairs.record(db, SCOPE, dict(message(first), revision='wrong')))
            self.assertFalse(device_pairs.record(db, SCOPE, dict(message(first), source=second['left'])))
            self.assertFalse(device_pairs.record(db, OTHER_SITE, message(first)))
            device_pairs.sync(db, SCOPE, [second])
            self.assertFalse(device_pairs.record(db, SCOPE, message(first, 'late')))
            self.assertEqual([r[0] for r in db.execute('SELECT body FROM device_messages')], ['body-0'])
            self.assertFalse(device_pairs.record(db, SCOPE, message(second, '0')))
            root = message(second, '0')
            answer = dict(root, kind='result', state='completed', event_id='answer', body='done',
                          source=root['target'], target=root['source'],
                          source_instance='local', target_instance='remote')
            self.assertFalse(device_pairs.record(db, SCOPE, dict(answer, kind='unknown')))
            self.assertTrue(device_pairs.record(db, SCOPE, answer))
            self.assertFalse(device_pairs.record(db, SCOPE, answer))
            late = dict(answer, kind='status', state='running', event_id='late')
            self.assertFalse(device_pairs.record(db, SCOPE, late))

    def test_stale_probe_cannot_publish_available_state(self):
        self.card(self.a)
        with self.monitor.lock, self.monitor.db as db:
            row = dict(self.monitor.rows[self.a], state='idle',
                       capabilities=dict(identify=True, read=True, execute=True))
            self.monitor._save(dict(row, status='missing', archived=None))
            card, = device_pairs.cards(db, SCOPE, {self.a: row})
            self.assertEqual(card['state'], 'unavailable')
            self.assertFalse(any(card['capabilities'].values()))

    def test_ambiguous_pair_id_rejected_without_changing_cache(self):
        first, other = pair(self.card(self.a)), pair(self.card(self.b))
        with self.monitor.lock, self.monitor.db as db:
            device_pairs.sync(db, SCOPE, [first])
        with self.assertRaises(ValueError), self.monitor.lock, self.monitor.db as db:
            device_pairs.sync(db, SCOPE, [first, other])
        with self.monitor.lock, self.monitor.db as db:
            self.assertTrue(device_pairs.record(db, SCOPE, message(first)))
            self.assertFalse(device_pairs.record(db, SCOPE, message(other)))

    def test_local_disconnect_suppresses_stale_poll(self):
        card = self.card(self.x)
        first, second = pair(card), pair(card, 'p2')
        with self.monitor.lock, self.monitor.db as db:
            device_pairs.set_policy(db, SCOPE, self.x, card['card_revision'], 'allow')
            device_pairs.sync(db, SCOPE, [first, second])
            self.assertFalse(device_pairs.disconnect(db, SCOPE, 'p1', 'stale'))
            self.assertTrue(device_pairs.disconnect(db, SCOPE, 'p1', 'rev-p1'))
            device_pairs.sync(db, SCOPE, [first, second])
            self.assertFalse(device_pairs.record(db, SCOPE, message(first)))
            self.assertTrue(device_pairs.record(db, SCOPE, message(second)))
            self.assertEqual(device_pairs.pending(db, SCOPE), [dict(pair_id='p1', revision='rev-p1')])
        self.assertEqual(self.card(self.x)['policy'], 'allow')

    def test_retire_every_scope(self):
        self.monitor.rename(self.x, '同名项目')
        before = {scope: self.card(self.x, scope) for scope in (SCOPE, OTHER_SITE)}
        old_id = before[SCOPE]['agent_id']
        with self.monitor.lock, self.monitor.db as db:
            for scope, card in before.items():
                device_pairs.set_policy(db, scope, self.x, card['card_revision'], 'allow')
                device_pairs.sync(db, scope, [pair(card)])
                self.assertTrue(device_pairs.record(db, scope, message(pair(card))))
        self.assertTrue(self.monitor.remove(self.x))
        self.monitor.close()
        self.monitor.start()
        fresh = next(r['key'] for r in self.monitor.discover() if r['sid'] == 'session-' + SID)
        self.monitor.add(fresh)
        self.monitor.rename(fresh, '同名项目')
        self.wait_for(fresh, status='ready')
        reimported_id = self.card(fresh)['agent_id']
        self.assertNotEqual(reimported_id, old_id)
        for scope, card in before.items():
            self.assertEqual(self.card(fresh, scope)['policy'], 'confirm')
            with self.monitor.lock, self.monitor.db as db:
                device_pairs.sync(db, scope, [pair(card)])
                self.assertFalse(device_pairs.connections(db, scope))
                self.assertFalse(device_pairs.record(db, scope, message(pair(card))))
                self.assertEqual(device_pairs.pending(db, scope), [dict(pair_id='p1', revision='rev-p1')])
                self.assertIsNone(db.execute('SELECT 1 FROM device_messages').fetchone())

    def test_revocation_failure_rolls_back_monitor_removal(self):
        card = self.card(self.a)
        with self.monitor.lock, self.monitor.db as db:
            device_pairs.sync(db, SCOPE, [pair(card)])
            db.execute("""CREATE TRIGGER block BEFORE DELETE ON sessions
                       BEGIN SELECT RAISE(ABORT, 'blocked'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.monitor.remove(self.a)
        with self.monitor.lock, self.monitor.db as db:
            self.assertFalse(device_pairs.pending(db, SCOPE))
            self.assertTrue(device_pairs.record(db, SCOPE, message(pair(card))))

    def test_offline_archive_retires_only_confirmed_binding(self):
        card = self.card(self.x)
        with self.monitor.lock, self.monitor.db as db:
            device_pairs.sync(db, SCOPE, [pair(card)])
            device_pairs.set_policy(db, SCOPE, self.x, card['card_revision'], 'allow')
        self.monitor.close()
        self.archive.unlink()
        self.monitor.start()
        self.wait_for(self.x, status='ready', archived=None)
        self.assertEqual(self.card(self.x)['policy'], 'allow')
        self.monitor.close()
        write_json(self.archive, dict(archivedSessionIds=['session-' + SID]))
        self.monitor.start()
        self.wait_for(self.x, archived=True)
        with self.monitor.lock, self.monitor.db as db:
            self.assertFalse(device_pairs.cards(db, SCOPE, {self.x: self.monitor.rows[self.x]}))
            self.assertEqual(device_pairs.pending(db, SCOPE), [dict(pair_id='p1', revision='rev-p1')])

    def test_verified_native_project_change_retires_binding(self):
        card = self.card(self.a)
        with self.monitor.lock, self.monitor.db as db:
            device_pairs.sync(db, SCOPE, [pair(card)])
        self.monitor.close()
        new_root = self.home / 'new' / 'test 项目'
        new_root.mkdir(parents=True)
        self.db.execute('UPDATE threads SET cwd=? WHERE id=?', (str(new_root), SID))
        self.db.commit()
        path = self.home / 'sessions' / '2026/01/01' / f'rollout-2026-01-01T00-00-00-{SID}.jsonl'
        path.write_bytes(lines(dict(type='session_meta', payload=dict(id=SID, cwd=str(new_root)))))
        self.monitor.start()
        self.wait_for(self.a, status='invalid')
        with self.monitor.lock, self.monitor.db as db:
            self.assertFalse(device_pairs.connections(db, SCOPE))
            self.assertEqual(device_pairs.pending(db, SCOPE), [dict(pair_id='p1', revision='rev-p1')])

    def point_worktree_at(self, repo):
        gitdir = self.home / repo / '.git' / 'worktrees' / 'wt'
        (self.root / '.git').write_text(f'gitdir: {gitdir.as_posix()}\n', encoding='utf-8')

    def reimport_codex(self):
        self.monitor.remove(self.a)
        self.a = next(r['key'] for r in self.monitor.discover() if r['sid'] == SID)
        self.monitor.add(self.a)
        self.wait_for(self.a, status='ready')

    def test_same_worktree_new_repo_retires_every_scope(self):
        self.point_worktree_at('repoA')
        self.reimport_codex()
        old = {scope: self.card(self.a, scope) for scope in (SCOPE, OTHER_SITE)}
        with self.monitor.lock, self.monitor.db as db:
            previous = dict(self.monitor.rows[self.a])
            for scope, card in old.items():
                self.assertEqual(card['project_label'], 'repoA')
                device_pairs.set_policy(db, scope, self.a, card['card_revision'], 'allow')
                device_pairs.sync(db, scope, [pair(card)])
                self.assertTrue(device_pairs.record(db, scope, message(pair(card))))
        self.monitor.close()
        self.point_worktree_at('repoB')
        self.monitor.start()
        self.wait_for(self.a, status='ready')
        self.assertEqual(self.monitor.detail(self.a)['project'], str(self.home / 'repoA'))
        with self.monitor.lock, self.monitor.db as db:
            for scope in old:
                self.assertEqual(device_pairs.pending(db, scope), [dict(pair_id='p1', revision='rev-p1')])
                self.assertFalse(device_pairs.connections(db, scope))
                self.assertFalse(device_pairs.cards(db, scope, {self.a: previous}))
                self.assertFalse(device_pairs.cards(db, scope, {self.a: self.monitor.rows[self.a]}))
                self.assertNotIn(self.a, device_pairs.bindings(db, scope))
            self.assertIsNone(db.execute('SELECT 1 FROM device_messages').fetchone())
        self.reimport_codex()
        fresh = self.card(self.a)
        self.assertEqual((fresh['project_label'], fresh['policy']), ('repoB', 'confirm'))
        self.assertNotEqual(fresh['agent_id'], old[SCOPE]['agent_id'])

    def test_missing_worktree_marker_pauses_without_forgetting(self):
        self.point_worktree_at('repoA')
        self.reimport_codex()
        card = self.card(self.a)
        with self.monitor.lock, self.monitor.db as db:
            device_pairs.set_policy(db, SCOPE, self.a, card['card_revision'], 'allow')
            device_pairs.sync(db, SCOPE, [pair(card)])
        self.monitor.close()
        (self.root / '.git').unlink()
        self.monitor.start()
        self.wait_for(self.a, status='ready')
        caps = dict(identify=True, read=True, execute=True)
        paused = self.card(self.a, state='idle', capabilities=caps)
        self.assertEqual(paused['state'], 'unavailable')
        self.assertFalse(any(paused['capabilities'].values()))
        with self.monitor.lock, self.monitor.db as db:
            self.assertFalse(device_pairs.pending(db, SCOPE))
            self.assertFalse(device_pairs.bindings(db, SCOPE)[self.a]['project_verified'])
            self.assertFalse(device_pairs.connections(db, SCOPE)[0]['project_verified'])
            self.assertFalse(device_pairs.record(db, SCOPE, message(pair(card))))
        self.point_worktree_at('repoA')
        end = time.monotonic() + 4
        while time.monotonic() < end:
            restored = self.card(self.a, state='idle', capabilities=caps)
            if restored['state'] == 'idle':
                break
            time.sleep(.02)
        self.assertEqual((restored['state'], restored['agent_id'], restored['policy']),
                         ('idle', card['agent_id'], 'allow'))
        with self.monitor.lock, self.monitor.db as db:
            self.assertTrue(device_pairs.record(db, SCOPE, message(pair(card))))
        self.point_worktree_at('repoB')
        end = time.monotonic() + 4
        while time.monotonic() < end:
            with self.monitor.lock, self.monitor.db as db:
                if device_pairs.pending(db, SCOPE):
                    break
            time.sleep(.02)
        with self.monitor.lock, self.monitor.db as db:
            self.assertEqual(device_pairs.pending(db, SCOPE), [dict(pair_id='p1', revision='rev-p1')])
            self.assertFalse(device_pairs.connections(db, SCOPE))
