"""验证本机通讯地址与原生会话的独立生命周期。"""
import tempfile
import unittest

from link import mail_store, peers, sessions
from link.ported import read_json, write_json
from tests.test_peers import make_user


class TestMailIdentity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store, self.agent = make_user(tmp.name, 'bob')
        self.old = sessions.get_session(self.store, self.agent)
        peers.configure(self.store, 'https://host', 'x' * 43)
        self.settings = peers.config(self.store)
        mail_store.account(self.store, self.settings, 'bob')

    def join(self, project='p'):
        ticket = sessions.issue_join(self.store, project, 'claude')
        return sessions.join_session(self.store, ticket, {sessions.SESSION_ENV['claude']: project}, self.store.root)

    def test_rebind_rejects_old_session(self):
        old_version = mail_store.bind(self.store, self.agent, self.agent)
        original = mail_store.identity(self.store, self.old)
        sessions.leave_session(self.store, self.agent)
        new = self.join()
        new_version = mail_store.bind(self.store, self.agent, new['agent_id'])
        self.assertGreater(new_version, old_version)
        with self.assertRaises(ValueError):
            mail_store.identity(self.store, self.old)
        self.assertEqual(mail_store.identity(self.store, new), dict(original, binding_version=new_version))
        with self.assertRaises(ValueError):
            mail_store.bind(self.store, new['agent_id'], new['agent_id'])

    def test_project_and_direct_switch(self):
        mail_store.bind(self.store, self.agent, self.agent)
        path = self.store.root / 'cli_projects.json'
        projects = read_json(path, {})
        projects['q'] = dict(projects['p'], project_id='q')
        write_json(path, projects)
        with self.assertRaises(ValueError):
            mail_store.bind(self.store, self.agent, self.join('q')['agent_id'])
        new = self.join()
        mail_store.bind(self.store, self.agent, new['agent_id'])
        with self.assertRaises(ValueError):
            mail_store.identity(self.store, self.old)

    def test_scope_and_poll_conflict(self):
        mail_store.bind(self.store, self.agent, self.agent)
        peers.update(self.store, self.settings, error='conflict')
        address = mail_store.identity(self.store, self.old)
        for url, user in [('https://host', 'alice'), ('https://other', 'bob')]:
            peers.configure(self.store, url, 'y' * 43)
            with self.assertRaises(ValueError):
                mail_store.account(self.store, self.settings, 'bob')
            mail_store.account(self.store, peers.config(self.store), user)
            self.assertEqual(mail_store.device_id(self.store), address['device_id'])
            with self.assertRaises(ValueError):
                mail_store.identity(self.store, self.old)
            with self.assertRaises(ValueError):
                mail_store.bind(self.store, self.agent, self.agent)
