"""验证空闲证据、合并通知与换绑。"""
import sqlite3
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from link import mail_wake as wake, mail_store as mail, sessions, workspace, provider_switch
from tests import test_mail_store


class TestMailWake(unittest.TestCase):
    def setUp(self):
        test_mail_store.TestMailStore.setUp(self)
        check = patch('link.mail_wake.mail_sync.check', side_effect=mail.event)
        self.check = check.start()
        self.addCleanup(check.stop)

    join = test_mail_store.TestMailStore.join
    receive = test_mail_store.TestMailStore.receive
    item = test_mail_store.TestMailStore.item

    def report(self, busy=False, **kwargs):
        wake.report(self.store, self.old, busy, **kwargs)

    @patch('link.mail_wake.codex.notify', return_value='notified')
    def test_busy_then_idle_coalesces(self, notify):
        self.receive(self.item('first', body='secret.txt'))
        self.receive(self.item('second', seq=2))
        for state in (None, True):
            self.report(state)
            wake.sweep(self.store)
        self.report(False, switching=True)
        wake.sweep(self.store)
        self.report(False, exited=True)
        wake.sweep(self.store)
        self.report()
        with patch('link.mail_wake.now', return_value=time.time() + 60):
            wake.sweep(self.store)
        notices_while_busy = notify.call_count
        wake.sweep(self.store)
        wake.sweep(self.store)
        notices_after_idle = notify.call_count
        self.assertEqual((notices_while_busy, notices_after_idle), (0, 1))
        self.assertNotIn('secret', str(notify.call_args))
        with patch('link.mail_wake.RETRY', 0):
            wake.sweep(self.store)
        self.assertEqual(notify.call_count, 2)
        event = mail.event(self.store, self.old)
        self.assertEqual(len(wake.take(self.store, self.old, event)), 2)
        wake.sweep(self.store)
        self.assertEqual(notify.call_count, 2)

    @patch('link.mail_wake.codex.notify')
    def test_rebind(self, notify):
        self.receive(self.item('one'))
        event = mail.event(self.store, self.old)
        self.report()
        mail.take(self.store, self.old, event)
        new = self.join()
        mail.bind(self.store, self.agent, new['agent_id'])
        wake.sweep(self.store)
        notify.assert_not_called()
        with self.assertRaises(ValueError):
            wake.take(self.store, self.old, event)
        self.assertFalse(mail.event(self.store, new))
        handover = wake.handover(self.store, new)
        self.assertTrue(handover)
        self.assertEqual(wake.take(self.store, new, handover), [])
        self.assertIsNone(wake.handover(self.store, new))
        self.assertTrue(mail.history(self.store, new)[0]['pending_reply'])

    def test_listener_lost(self):
        self.receive(self.item('one'))
        session = self.join()
        mail.bind(self.store, self.agent, session['agent_id'])
        wake.report(self.store, session, False)
        self.assertEqual(wake.watch(self.store, session, .02), '')
        wake.sweep(self.store)
        self.check.assert_not_called()

    def test_queue_contains_fixed_command_only(self):
        self.receive(self.item('one', body='sensitive review'))
        self.report()
        with patch('link.adapters.codex.available', return_value=True), \
                patch('link.adapters.codex.launch_argv', return_value=['codex']), \
                patch('link.adapters.codex.subprocess.run', return_value=SimpleNamespace(returncode=0)) as run:
            wake.sweep(self.store)
        args = run.call_args.args[0]
        self.assertEqual(args[1:5], ['queue', '--thread', 'private-bob', '--message'])
        self.assertIn('mail take --event ' + mail.event(self.store, self.old), args[5])
        self.assertNotIn('sensitive', args[5])

    def test_listeners(self):
        self.receive(self.item('one'))
        for runtime in ('claude', 'dsh'):
            token = sessions.issue_join(self.store, 'p', runtime)
            session = sessions.join_session(self.store, token, {sessions.SESSION_ENV[runtime]: runtime}, self.store.root)
            mail.bind(self.store, self.agent, session['agent_id'])
            wake.report(self.store, session, True)
            result = []
            thread = threading.Thread(target=lambda: result.append(wake.watch(self.store, session, 3)))
            thread.start()
            try:
                wake.sweep(self.store)
                self.assertFalse(result)
                wake.report(self.store, session, False)
                for _ in range(30):
                    wake.sweep(self.store)
                    if result:
                        break
                    time.sleep(.04)
            finally:
                thread.join()
            self.assertEqual(result, ['ready ' + mail.event(self.store, session)])

    @patch('link.mail_wake.codex.notify')
    def test_recheck_and_manual_take(self, notify):
        self.receive(self.item('one'))
        self.report()

        def changed(store, session):
            self.report(True)
            return mail.event(store, session)

        self.check.side_effect = changed
        wake.sweep(self.store)
        notify.assert_not_called()
        event = mail.event(self.store, self.old)
        self.check.side_effect = ValueError('revoked')
        with self.assertRaises(ValueError):
            wake.take(self.store, self.old, event)
        self.assertEqual(mail.event(self.store, self.old), event)
        self.report(None)
        self.check.side_effect = mail.event
        self.assertEqual(len(wake.take(self.store, self.old, event)), 1)
        self.assertEqual(len(mail.pending(self.store, 'claimed')), 1)

    @patch('link.mail_wake.codex.notify', return_value='notified')
    def test_busy_after_lookup_does_not_reserve_notice(self, notify):
        self.receive(self.item('one'))
        self.report()

        def lookup(store, agent_id):
            self.report(True)
            return 'private-bob'

        with patch.object(sessions, 'native_id', side_effect=lookup):
            wake.sweep(self.store)
        notify.assert_not_called()
        self.report()
        wake.sweep(self.store)
        notify.assert_called_once()

    @patch('link.mail_wake.host_alive', return_value=True)
    def test_reap_without_browser(self, alive):
        token = sessions.issue_join(self.store, 'p', 'codex', 'embedded')
        env = {'LINK_TERMINAL_ID': 'embedded', sessions.SESSION_ENV['codex']: 'other'}
        session = sessions.join_session(self.store, token, env, self.store.root)
        mail.bind(self.store, self.agent, session['agent_id'])
        terminals = Mock()
        terminals.list_terminals.return_value = [dict(terminal_id='embedded', exited=False)]
        terminals.mail_busy.return_value = False
        server = SimpleNamespace(store=self.store, terminals=terminals)
        with patch.object(wake, 'report', side_effect=sqlite3.OperationalError('locked')):
            workspace.reap(server)
        self.assertEqual(wake.status(self.store, session), 'waiting')
        terminals.mail_busy.reset_mock()
        workspace.reap(server)
        terminals.mail_busy.assert_called_once_with('embedded', 'other')
        self.assertEqual(wake.status(self.store, session), 'idle')
        alive.return_value = False
        self.assertEqual(wake.status(self.store, session), 'waiting')

    def test_native_states(self):
        for runtime in ('codex', 'claude', 'dsh'):
            provider = provider_switch.ProviderSession(None, self.store.root, runtime, 90, 30, None)
            self.addCleanup(provider.cleanup)
            self.assertIsNone(provider.mail_busy('sid'))
            provider.codex_line = ('sid', 'model')
            with patch.object(provider, 'report', return_value=dict(session_id='sid', busy=True)) as report:
                provider.observe_codex('\x1b]7501;state=working:app=codex\x1b\\')
                self.assertIs(provider.mail_busy('sid'), True)
                provider.observe_codex('\x1b]7501;state=done:app=codex\x1b\\')
                report.return_value['busy'] = False
                self.assertIs(provider.mail_busy('sid'), False)
                self.assertIsNone(provider.mail_busy('another'))
                provider.state = 'switching'
                self.assertIsNone(provider.mail_busy('sid'))
