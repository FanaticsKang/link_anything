"""用临时账号验证工作台通讯管理。"""
import unittest
from unittest.mock import patch

from link import mail_store, mail_sync, peers, sessions
from tests import test_workspace, uichrome
from link.ported import write_json


def prepare(store):
    peers.configure(store, 'http://127.0.0.1:1', 't' * 43)
    mail_store.account(store, peers.config(store), 'bob')
    agent_ids = []
    for runtime in ('codex', 'claude'):
        ticket = sessions.issue_join(store, 'p', runtime)
        session = sessions.join_session(store, ticket, {sessions.SESSION_ENV[runtime]: runtime}, store.root)
        agent_ids.append(session['agent_id'])
    return agent_ids


class TestMailWorkspace(unittest.TestCase):
    call = test_workspace.WorkspaceCase.call

    def setUp(self):
        test_workspace.WorkspaceCase.setUp(self)
        write_json(self.store.root / 'cli_projects.json', {'p': dict(project_id='p', root=str(self.store.root))})
        self.aid, self.target = prepare(self.store)
        self.card = dict(agent_id=self.aid, name='Review', visibility='protected', users=['ann'],
                         direction='both', images=True, files=False)
        self.base = dict(instance=peers.config(self.store)['instance'], confirmed=True, agent_id=self.aid)

    def test_rebind_requires_owner_confirmation(self):
        mail_store.bind(self.store, self.aid, self.aid)
        old = sessions.get_session(self.store, self.aid)
        binding_before = mail_store.identity(self.store, old)
        data = dict(self.base, session_id=self.target, binding_version=1)
        self.call('/api/mail_rebind', dict(data, confirmed=False), 403)
        binding_after_cancel = mail_store.identity(self.store, old)
        self.assertEqual(binding_after_cancel, binding_before)
        self.call('/api/mail_rebind', data)
        self.call('/api/mail_rebind', dict(data, session_id=self.aid), 409)
        with self.assertRaises(ValueError):
            mail_store.identity(self.store, old)

    def test_stale_creation_cannot_rebind(self):
        bind = mail_store.bind

        def other_window(store, aid, session_id, **kwargs):
            bind(store, aid, aid)
            bind(store, aid, self.target)
            return bind(store, aid, session_id, **kwargs)

        with patch('link.mail_store.bind', side_effect=other_window):
            self.call('/api/mail_configure', dict(self.base, card=self.card), 409)
        target = sessions.get_session(self.store, self.target)
        self.assertEqual(mail_store.identity(self.store, target)['binding_version'], 2)
        self.assertEqual(mail_sync.state(self.store)['agents'], [])

    def test_permissions(self):
        path = '/api/mail_configure'
        data = dict(self.base, card=self.card)
        self.call(path, data, 403, Authorization='')
        self.call(path, data, 403, Origin='https://example.com')
        self.call(path, dict(data, confirmed=1), 403)
        self.call(path, dict(data, card=dict(self.card, direction='bad')), 400)
        self.assertEqual(mail_sync.state(self.store)['agents'], [])
        with patch('link.mail_sync.call') as remote:
            for visibility, direction in zip(('protected', 'private', 'public'), ('both', 'receive', 'send')):
                card = dict(self.card, visibility=visibility, direction=direction,
                            users=['ann'] if visibility == 'protected' else [],
                            images=direction != 'send', files=direction == 'send')
                self.call(path, dict(data, card=card))
                self.assertEqual(mail_sync.state(self.store)['agents'], [card])
            remote.assert_not_called()

    def test_manual_restore_and_disconnect(self):
        self.call('/api/mail_configure', dict(self.base, card=self.card))
        session = sessions.get_session(self.store, self.aid)
        peer = dict(user_id='ann', device_id='d', agent_id='a')
        mail_store.connections(self.store, session, add=('old', peer))
        with patch('link.mail_sync.call', return_value={}) as remote:
            self.call('/api/mail_disconnect', dict(self.base, connection_id='old'))
            self.assertIsNone(mail_store.connections(self.store, session, lookup='old'))
            self.call('/api/mail_configure', dict(self.base, card=self.card))
            remote.assert_called_once()
            item = dict(sender=peer, message_id='chosen', connection_id='new')
            self.call('/api/mail_restore', dict(self.base, **item))
            remote.assert_called_with(self.store, 'restore', item, scope=mail_store.context(self.store))

    def test_directory_and_connect(self):
        self.call('/api/mail_configure', dict(self.base, card=self.card))
        scope = mail_store.context(self.store)
        session = sessions.get_session(self.store, self.aid)
        owner = dict(user_id=scope['user_id'], device_id=scope['device_id'], agent_id=self.aid)
        peer = dict(user_id='ann', device_id='d', agent_id='a')
        with patch('link.mail_sync.call') as remote:
            self.call('/api/mail_state', {})
            self.call('/api/workspace')
            remote.assert_not_called()
            remote.return_value = dict(connection_id='new')
            self.call('/api/mail_connect', dict(self.base, recipient=peer))
            self.assertEqual(mail_store.connections(self.store, session, lookup='new'), peer)
            msg = dict(sender=owner, recipient=peer, message_id='m')
            remote.side_effect = [dict(contacts=[]), dict(connections=[dict(sender=owner, recipient=peer,
                                                                          connection_id='new')]),
                                  dict(items=[msg, dict(msg, sender=peer)])]
            result = self.call('/api/mail_directory', self.base)
            self.assertEqual(result['items'], [msg])

    def test_cli_denies_management(self):
        from link import mail_cli
        session = sessions.get_session(self.store, self.aid)
        with patch('sys.stderr'), patch('link.mail_sync.call') as remote:
            for op in ('configure', 'rebind', 'restore'):
                with self.assertRaises(SystemExit):
                    mail_cli.main([op], self.store, session)
            remote.assert_not_called()


class TestMailPage(uichrome.UiChromeCase):
    def test_publish_cancel_and_directory(self):
        self.start_ui()
        write_json(self.store.root / 'cli_projects.json', {'p': dict(project_id='p', root=str(self.store.root))})
        prepare(self.store)
        self.page = test_workspace.cdp.CDPPage(test_workspace.cdp.find_page(self.port, '', timeout=10), timeout=10)
        self.addCleanup(self.page.close)
        self.page.send('Page.navigate', {'url': self.server.workspace_url})
        self.wait("!!document.querySelector('#mail') && !!state && state.sessions.length === 2")
        self.click('#mail')
        self.wait("document.querySelectorAll('.mail-row').length === 2")
        self.click('.mail-row button')
        self.assertEqual(self.js("document.querySelector('#fields select').value"), 'private')
        self.assertTrue(self.js("$('apply').getBoundingClientRect().bottom <= innerHeight"))
        self.click('#cancel')
        self.assertEqual(mail_sync.state(self.store)['agents'], [])
        self.click('#mail')
        self.wait("document.querySelectorAll('.mail-row').length === 2")
        self.click('.mail-row button')
        self.click('#apply')
        self.wait("$('fields').innerText.includes('本地待同步')")
        self.click('.mail-row button')
        self.js("document.querySelector('#fields input').value='Changed'")
        self.click('#cancel')
        self.assertNotEqual(mail_sync.state(self.store)['agents'][0]['name'], 'Changed')
        self.click('#mail')
        self.wait("$('fields').innerText.includes('目录与连接')")
        peer = dict(user_id='ann', device_id='d', agent_id='a', name='Review',
                    online=False, visibility='private', can_connect=False)
        with patch('link.mail_sync.call', side_effect=[dict(contacts=[peer]), dict(connections=[]), dict(items=[])]):
            self.click('.mail-row button:nth-of-type(2)')
            self.wait("$('fields').innerText.includes('设备目录')")
            self.assertTrue(self.js("document.querySelector('.mail-row button').disabled"))
