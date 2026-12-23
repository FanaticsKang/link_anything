"""跨用户名片及本机配置的权限边界。"""
import json
import tempfile
import unittest
from pathlib import Path

from link import peers, sessions
from link.ported import write_json
from link.store import Store


def make_user(root, user, runtime='codex'):
    store = Store(Path(root) / user)
    write_json(store.root / 'cli_projects.json', {'p': {'project_id': 'p', 'root': str(store.root.resolve())}})
    token = sessions.issue_join(store, 'p', runtime)
    env = {sessions.SESSION_ENV[runtime]: 'private-' + user}
    return store, sessions.join_session(store, token, env, store.root)['agent_id']


def serve(store, agent_id, revision='a' * 32):
    sessions.update_session(store, agent_id, name='标定', description='车型 A', capabilities=['extrinsics'],
                            users=['alice'], role='serving', revision=revision)


class TestPeers(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store, self.agent = make_user(tmp.name, 'bob', 'claude')

    def test_only_published_fields(self):
        self.assertEqual(peers.card(self.store, 'bob'), [])
        serve(self.store, self.agent)
        card, = peers.card(self.store, 'bob')
        self.assertEqual(card, dict(agent_id=self.agent, name='标定', description='车型 A',
                                    capabilities=['extrinsics'], availability='ready',
                                    allowed_users=['alice'], revision='a' * 32))
        sessions.update_session(self.store, self.agent, role='probing')
        self.assertEqual(peers.card(self.store, 'bob'), [])
        sessions.update_session(self.store, self.agent, role='serving', users=[])
        self.assertEqual(peers.card(self.store, 'bob'), [])

    def test_configuration_never_discloses_credentials_or_falls_back(self):
        for url in ('http://outside', 'http://127.0.0.1.evil', 'https://u:p@localhost',
                    'https://host/a', 'https://host?token=a', 'https://host:99999'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                peers.configure(self.store, url, 'x' * 43)
        with self.assertRaises(ValueError):
            peers.configure(self.store, 'https://host', 'short')
        peers.configure(self.store, 'https://host', 'x' * 43)
        self.assertNotIn('x' * 43, json.dumps(peers.state(self.store)))
        self.assertFalse(peers.state(self.store)['connected'])
        self.assertEqual(peers.directory(self.store), [])
        serve(self.store, self.agent)
        peers.configure(self.store, '', '')
        self.assertEqual(peers.card(self.store, 'bob'), [])
        self.assertEqual(peers.state(self.store)['url'], '')
