"""使用隔离的监控记录、临时证书、回环服务和当前用户的 DPAPI。"""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import ssl
import subprocess
import threading
import time
import unittest
from unittest.mock import patch

from link import device_pairs
from link.collaboration import Collaboration
from link.desktop_monitor import DesktopMonitor
from link.device_link import DeviceLink
from tests.test_collaboration import Runtime
from tests.test_desktop_consultation import wait_until
from tests.test_device_pairs import message, pair
from tests.test_local_pairs import PairFiles


class DeviceLinkTest(PairFiles):
    def setUp(self):
        super().setUp()
        self.password = secrets.token_hex(20)
        self.token = secrets.token_hex(32)
        self.calls = []
        self.replies = {}
        self.local = 'local'
        self.device = 'desktop'
        self.epoch = 'epoch'
        self.url = self.server()
        self.link = DeviceLink(self.monitor)
        self.addCleanup(self.link.close)

    def server(self, context=None):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(handler):
                path = handler.path.removeprefix('/v3/')
                data = json.loads(handler.rfile.read(int(handler.headers['Content-Length'])))
                self.calls.append((path, data, handler.headers.get('Authorization')))
                reply = self.replies.get(path, self.reply)
                status, response = reply(path, data) if callable(reply) else reply
                raw = json.dumps(response).encode()
                handler.send_response(status)
                if status == 307:
                    handler.send_header('Location', self.url + '/v3/redirected')
                handler.send_header('Content-Length', str(len(raw)))
                handler.end_headers()
                try:
                    handler.wfile.write(raw)
                except ConnectionError:
                    pass  # 超时测试中客户端已主动断开。

            def log_message(handler, *_):
                pass

        server = self.enterContext(ThreadingHTTPServer(('127.0.0.1', 0), Handler))
        if context:
            server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(server.shutdown)
        return ('https' if context else 'http') + f'://127.0.0.1:{server.server_port}'

    def reply(self, path, data):
        ok = dict(v=3, ok=True)
        if path == 'info':
            return 200, dict(ok, collaboration=1)
        if path == 'login':
            return 200, dict(ok, user_id=data['username'], device_id=self.device,
                             token=self.token, expires_at=time.time() + 600)
        if path == 'open':
            return 200, dict(ok, epoch=self.epoch, instance_id=self.local)
        if path == 'poll':
            devices = [dict(device_id=self.device, name='PC', online=True, instance_id=self.local),
                       dict(device_id='peer', name='other', online=True, instance_id='remote')]
            return 200, dict(ok, devices=devices, cards=data['cards'], pairs=[], events=[])
        if path == 'pairs/remove':
            return 200, dict(ok, pair_id=data['pair_id'])
        if path == 'check':
            return 200, dict(ok, valid=True, source_instance='remote', target_instance=self.local)
        if path == 'send':
            return 200, dict(ok, event_id=data['event']['event_id'])
        if path in ('logout', 'devices/remove'):
            return 200, dict(ok, device_id=data.get('device_id', self.device))
        return 404, dict(v=3, ok=False, error='not_found')

    def login(self, url=None, username='alice'):
        return self.link.login(url or self.url, username, self.password, 'PC')

    def connect(self):
        self.login()
        self.link.sync_once()
        with self.monitor.lock:
            self.binding = device_pairs.bindings(self.monitor.db, self.link.scope)[self.a]
        self.pair = pair(dict(self.binding, device_id=self.device))
        self.event = dict(message(self.pair), target_instance=self.local, expires_at=time.time() + 600)
        self.replies['poll'] = self.delivery
        self.assertEqual(self.link.sync_once(), [self.event])

    def delivery(self, path, data):
        code, response = self.reply(path, data)
        return code, dict(response, pairs=[self.pair], events=[self.event])

    def test_open_clock_offset_reset_and_logout(self):
        for skew in (-900, .1, 900):
            def opened(path, data):
                status, response = self.reply(path, data)
                return status, dict(response, server_time=time.time() + skew)

            self.replies['open'] = opened
            self.login()
            self.assertAlmostEqual(self.link.server_offset, skew, delta=.1)
            self.link.close()
            self.link = DeviceLink(self.monitor)
            self.addCleanup(self.link.close)
            self.link.request('logout', {})
            self.assertEqual(set(self.calls[-1][1]), {'v', 'instance_id', 'epoch'})
        self.replies['open'] = self.reply
        self.login()
        self.assertEqual(self.link.server_offset, 0)

    def test_invalid_clock_is_not_accepted_as_legacy(self):
        for stamp in (None, True, 0, -1, 10 ** 400):
            with self.subTest(stamp=stamp):
                self.replies['open'] = 200, dict(v=3, ok=True, epoch=self.epoch, instance_id=self.local,
                                                 server_time=stamp)
                with self.assertRaisesRegex(ValueError, 'invalid_response'):
                    self.login()
                self.assertFalse(self.link.online)

    def test_blocked_probe_keeps_polling_without_more_workers(self):
        self.login()
        entered, release = threading.Event(), threading.Event()
        calls = []

        def blocked(row):
            calls.append(row['key'])
            entered.set()
            release.wait(3)

        self.link.probe = blocked
        with ThreadPoolExecutor(1) as pool:
            sync = pool.submit(self.link.sync_once)
            try:
                self.assertTrue(entered.wait(1))
                sync.result(timeout=1)
                pool.submit(self.link.sync_once).result(timeout=1)
                self.assertEqual(len(calls), 1)
                self.assertTrue(self.link.online)
                self.assertEqual([p for p, *_ in self.calls[-2:]], ['poll', 'poll'])
                self.assertTrue(all(c['state'] == 'unavailable' for c in self.link.cards))
            finally:
                release.set()

    def test_probe_before_password(self):
        for reply in [(404, {}), (200, dict(v=2, ok=True)), (200, dict(v=3, ok=True, collaboration=True))]:
            self.calls.clear()
            self.replies['info'] = reply
            with self.assertRaisesRegex(ValueError, 'unsupported'):
                self.login()
            old_server_paths = [name for name, *_ in self.calls]
            assert old_server_paths == ['info']
            self.assertEqual(self.calls[0][1:], ({'v': 3}, None))

    def test_redirect_plain_http_and_bad_urls(self):
        for url in ('http://localhost', 'http://127.0.0.2', self.url + '/extra',
                    self.url + '?secret', self.url.replace('://', '://user:password@')):
            with self.assertRaises(ValueError):
                self.login(url)
        self.assertEqual(self.calls, [])
        self.replies['login'] = 307, {}
        with self.assertRaises(ValueError):
            self.login()
        self.assertEqual([name for name, *_ in self.calls], ['info', 'login'])

    @unittest.skipUnless(shutil.which('openssl'), '需要 OpenSSL 生成临时证书')
    def test_untrusted_certificate(self):
        cert, key = self.home / 'test.pem', self.home / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=localhost', '-addext', 'subjectAltName=IP:127.0.0.1',
                        '-keyout', key, '-out', cert], capture_output=True, check=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        url = self.server(context)
        with self.assertRaises(ValueError):
            self.login(url)
        self.assertEqual(self.calls, [])
        with patch.dict(os.environ, SSL_CERT_FILE=str(cert)):
            self.login(url)
        self.assertEqual([name for name, *_ in self.calls], ['info', 'login', 'open'])

    def test_dpapi_restart_logout_and_scope(self):
        self.assertEqual(self.link.sync_once(), [])
        self.assertEqual(self.calls, [])
        status = self.login(self.url + '/')
        self.assertEqual(self.link.scope, (self.url, 'alice', 'desktop'))
        self.assertEqual([name for name, *_ in self.calls], ['info', 'login', 'open'])
        self.assertEqual([auth for _, _, auth in self.calls], [None, None, 'Bearer ' + self.token])
        key = self.calls[1][1]['installation_key']
        self.assertRegex(key, '^[0-9a-f]{64}$')
        self.link.close()
        folder = self.monitor.path.parent / 'collaboration'
        self.assertTrue(any(folder.iterdir()))
        for secret in (key, self.password, self.token):
            self.assertNotIn(secret, str(status))
            for file in self.monitor.path.parent.rglob('*'):
                if file.is_file():
                    self.assertNotIn(secret.encode(), file.read_bytes())
        self.local = 'restarted'
        self.link = DeviceLink(self.monitor)
        self.addCleanup(self.link.close)
        self.link.sync_once()
        self.assertTrue(self.link.online)
        self.assertEqual([name for name, *_ in self.calls[-2:]], ['open', 'poll'])
        self.assertEqual(self.calls[-1][1]['instance_id'], 'restarted')
        self.assertEqual(self.calls[-1][2], 'Bearer ' + self.token)
        self.link.request('logout', {})
        self.assertIsNone(self.link.scope)
        self.link.close()
        self.link = DeviceLink(self.monitor)
        self.addCleanup(self.link.close)
        self.link.sync_once()
        self.assertEqual(self.calls[-1][0], 'logout')
        self.login(username='bob')
        self.login(self.server())
        self.login()
        keys = [data['installation_key'] for path, data, _ in self.calls if path == 'login']
        self.assertEqual(keys[-1], key)
        self.assertEqual(len(set(keys)), 3)
        self.assertFalse(any(auth for path, _, auth in self.calls if path in ('info', 'login')))

    def test_protection_failure_never_creates_a_live_session(self):
        with patch('link.device_link._dpapi', side_effect=ValueError('credentials_unavailable')):
            with self.assertRaisesRegex(ValueError, 'credentials_unavailable'):
                self.login()
        self.assertIsNone(self.link.scope)
        self.assertEqual(self.link.sync_once(), [])
        self.assertNotIn('login', [path for path, *_ in self.calls])

    def test_single_disconnect_during_poll_does_not_reset_other_pairs(self):
        self.connect()
        second = pair(dict(self.binding, device_id=self.device), 'p2')
        entered, resume = threading.Event(), threading.Event()

        def delayed(path, data):
            status, reply = self.delivery(path, data)
            entered.set()
            resume.wait(4)
            return status, dict(reply, pairs=[self.pair, second])

        with self.monitor.lock, self.monitor.db as db:
            device_pairs.sync(db, self.link.scope, [self.pair, second])
        before = self.link.generation
        self.replies['poll'] = delayed
        with ThreadPoolExecutor() as pool:
            old = pool.submit(self.link.sync_once)
            self.assertTrue(entered.wait(2))
            try:
                self.link.request('pairs/remove', dict(pair_id='p1', revision='rev-p1'))
            finally:
                resume.set()
            self.assertEqual(old.result(2), [])
        self.assertTrue(self.link.online)
        self.assertEqual(self.link.generation, before)
        with self.monitor.lock:
            current, = device_pairs.connections(self.monitor.db, self.link.scope)
            self.assertEqual(current['pair_id'], 'p2')

    def test_revoke_before_receive(self):
        self.connect()
        self.calls.clear()
        with self.monitor.lock, self.monitor.db as db:
            self.assertTrue(device_pairs.disconnect(db, self.link.scope, 'p1', 'rev-p1'))
        self.assertFalse(self.link.check(self.event))
        self.replies.pop('poll')
        self.link.sync_once()
        calls = [name for name, *_ in self.calls]
        assert calls.index('pairs/remove') < calls.index('poll')
        self.assertEqual(self.calls[0][1], dict(v=3, epoch='epoch', instance_id='local',
                                              pair_id='p1', revision='rev-p1'))
        with self.monitor.lock:
            self.assertEqual(device_pairs.pending(self.monitor.db, self.link.scope), [])

    def test_only_v3_unavailable_completes_pending_revoke(self):
        self.connect()
        self.replies.pop('poll')
        self.replies['pairs/remove'] = 503, {}
        with self.assertRaises(ValueError):
            self.link.request('pairs/remove', dict(pair_id='p1', revision='rev-p1'))
        for response in [(404, {}), (404, dict(v=2, ok=False, error='unavailable')),
                         (404, dict(v=3, ok=False, error='not_found')),
                         (409, dict(v=3, ok=False, error='unavailable')),
                         (200, dict(v=3, ok=True, pair_id='wrong'))]:
            self.calls.clear()
            self.replies['pairs/remove'] = response
            self.assertEqual(self.link.sync_once(), [])
            self.assertNotIn('poll', [name for name, *_ in self.calls])
            with self.monitor.lock:
                self.assertFalse(device_pairs.connections(self.monitor.db, self.link.scope))
                self.assertEqual(len(device_pairs.pending(self.monitor.db, self.link.scope)), 1)
        self.replies['pairs/remove'] = 404, dict(v=3, ok=False, error='unavailable')
        self.link.sync_once()
        self.assertEqual(self.calls[-1][0], 'poll')
        with self.monitor.lock:
            self.assertFalse(device_pairs.pending(self.monitor.db, self.link.scope))

    def test_old_response_after_relogin(self):
        self.connect()
        entered, resume = threading.Event(), threading.Event()

        def delayed(path, data):
            result = self.delivery(path, data)
            entered.set()
            resume.wait(4)
            return result

        self.replies['poll'] = delayed
        with ThreadPoolExecutor() as pool:
            old = pool.submit(self.link.sync_once)
            self.assertTrue(entered.wait(2))
            self.local = 'new'
            self.login(username='bob')
            resume.set()
            stale_deliveries = old.result(2)
        assert stale_deliveries == []
        self.assertEqual((self.link.scope[1], self.link.instance_id), ('bob', 'new'))
        self.assertFalse(self.link.devices)

    def test_logout_clears_before_io_and_late_reply_cannot_clear_new_login(self):
        self.login()
        entered, resume = threading.Event(), threading.Event()

        def delayed(path, data):
            entered.set()
            resume.wait(4)
            return self.reply(path, data)

        self.replies['logout'] = delayed
        with ThreadPoolExecutor() as pool:
            old = pool.submit(self.link.request, 'logout', {})
            self.assertTrue(entered.wait(2))
            try:
                self.assertIsNone(self.link.scope)
                restored = DeviceLink(self.monitor)
                self.addCleanup(restored.close)
                self.assertIsNone(restored.scope)
                self.login(username='bob')
            finally:
                resume.set()
            with self.assertRaisesRegex(ValueError, 'stale_connection'):
                old.result(2)
        self.assertEqual(self.link.scope[1], 'bob')

    def test_logout_before_sync_and_after_instance_reset(self):
        self.login()
        self.link.close()
        self.link = DeviceLink(self.monitor)
        self.addCleanup(self.link.close)
        for reason in ('restart', 'reset'):
            if reason == 'reset':
                self.login()
                self.replies['poll'] = 409, dict(v=3, ok=False, error='stale_instance')
                self.link.sync_once()
            self.assertFalse(self.link.instance_id)
            self.calls.clear()
            self.local = 'logout_' + reason
            self.assertEqual(self.link.request('logout', {}), dict(device_id='desktop'))
            self.assertEqual(self.calls, [('open', {'v': 3}, 'Bearer ' + self.token),
                                         ('logout', dict(v=3, instance_id=self.local, epoch='epoch'),
                                          'Bearer ' + self.token)])
            self.assertIsNone(self.link.scope)

    def test_logout_persistence_failure_blocks_restore_and_allows_retry(self):
        for operation, failure in (('_dpapi', ValueError('credentials_unavailable')), ('write_json', OSError())):
            with self.subTest(operation=operation):
                self.login()
                self.calls.clear()
                with patch('link.device_link.' + operation, side_effect=failure):
                    with self.assertRaisesRegex(ValueError, 'logout_pending'):
                        self.link.request('logout', {})
                self.assertEqual([name for name, *_ in self.calls], ['logout'])
                self.assertFalse(self.link.online)
                self.assertEqual(self.link.error, 'logout_pending')
                self.link.sync_once()
                self.link.close()
                self.link = DeviceLink(self.monitor)
                self.addCleanup(self.link.close)
                self.assertEqual(self.link.error, 'logout_pending')
                self.link.sync_once()
                self.assertEqual([name for name, *_ in self.calls], ['logout'])
                self.link.request('logout', {})
                self.assertIsNone(self.link.scope)
                self.link.close()
                self.link = DeviceLink(self.monitor)
                self.addCleanup(self.link.close)
                self.assertIsNone(self.link.scope)

    def test_unreadable_logout_marker_blocks_restore_until_explicit_retry(self):
        self.login()
        self.replies['logout'] = 500, dict(v=3, ok=False, error='internal_error')
        with patch('link.device_link.write_json', side_effect=PermissionError()):
            with self.assertRaisesRegex(ValueError, 'logout_pending'):
                self.link.request('logout', {})
        self.link.close()
        self.calls.clear()
        self.replies.clear()
        original = Path.stat

        def restricted(path, *args, **kwargs):
            if path.name == 'credentials.logout':
                raise PermissionError()
            return original(path, *args, **kwargs)

        with patch.object(Path, 'stat', restricted):
            self.link = DeviceLink(self.monitor)
            self.addCleanup(self.link.close)
        self.link.sync_once()
        self.assertEqual([name for name, *_ in self.calls], [])
        self.assertFalse(self.link.online)
        self.assertEqual(self.link.error, 'logout_pending')
        self.assertEqual(self.link.request('logout', {}), dict(device_id='desktop'))
        self.assertEqual([name for name, *_ in self.calls], ['open', 'logout'])
        self.assertIsNone(self.link.scope)

    def test_logout_with_unconfirmed_remote_result_reports_local_only(self):
        self.login()
        self.replies['logout'] = 500, dict(v=3, ok=False, error='internal_error')
        with self.assertRaisesRegex(ValueError, 'logged_out_locally'):
            self.link.request('logout', {})
        self.assertEqual(self.link.error, 'logged_out_locally')
        self.assertIsNone(self.link.scope)
        restored = DeviceLink(self.monitor)
        self.addCleanup(restored.close)
        self.assertIsNone(restored.scope)

    def test_logout_can_retry_when_storage_and_remote_fail_together(self):
        self.login()
        self.replies['logout'] = 500, dict(v=3, ok=False, error='internal_error')
        with patch('link.device_link.write_json', side_effect=PermissionError()), \
                patch('pathlib.Path.touch', side_effect=PermissionError()):
            with self.assertRaisesRegex(ValueError, 'logout_pending'):
                self.link.request('logout', {})
        self.assertEqual(self.calls[-1][0], 'logout')
        self.assertFalse(self.link.online)
        self.replies.clear()
        self.assertEqual(self.link.request('logout', {}), dict(device_id='desktop'))
        self.assertEqual([name for name, *_ in self.calls[-2:]], ['open', 'logout'])
        self.assertIsNone(self.link.scope)

    def test_logout_reopens_stale_session_once(self):
        self.login()
        self.local = 'new'
        self.calls.clear()

        def stale(path, data):
            if data['instance_id'] == 'local':
                return 409, dict(v=3, ok=False, error='stale_instance')
            return self.reply(path, data)

        self.replies['logout'] = stale
        self.assertEqual(self.link.request('logout', {}), dict(device_id='desktop'))
        self.assertEqual([name for name, *_ in self.calls], ['logout', 'open', 'logout'])
        self.assertEqual(self.calls[-1][1]['instance_id'], 'new')
        self.assertIsNone(self.link.scope)

    def test_delayed_logout_open_cannot_revoke_relogin(self):
        self.login()
        self.link.close()
        self.link = DeviceLink(self.monitor)
        self.addCleanup(self.link.close)
        entered, resume = threading.Event(), threading.Event()

        def delayed(path, data):
            result = self.reply(path, data)
            entered.set()
            resume.wait(4)
            return result

        self.replies['open'] = delayed
        with ThreadPoolExecutor() as pool:
            old = pool.submit(self.link.request, 'logout', {})
            self.assertTrue(entered.wait(2))
            try:
                self.replies.clear()
                self.local = 'fresh'
                self.token = secrets.token_hex(32)
                self.login()
            finally:
                resume.set()
            with self.assertRaisesRegex(ValueError, 'stale_connection'):
                old.result(2)
        self.assertNotIn('logout', [path for path, *_ in self.calls])
        self.assertEqual(self.link.instance_id, 'fresh')
        self.link.sync_once()
        self.assertTrue(self.link.online)

    def test_timeout_blocks_delivery_and_old_login_identity_is_checked(self):
        self.connect()
        with patch('link.device_link.IO_TIMEOUT', .03):
            def delayed(path, data):
                time.sleep(.1)
                return self.delivery(path, data)

            self.replies['poll'] = delayed
            self.assertEqual(self.link.sync_once(), [])
        self.assertFalse(self.link.online)
        self.assertFalse(self.link.check(self.event))
        self.device = 'unexpected'
        with self.assertRaisesRegex(ValueError, 'invalid_response'):
            self.login()
        self.assertIsNone(self.link.scope)

    def test_acks_only_after_record_and_check_instances(self):
        self.connect()
        self.assertTrue(self.link.check(self.event, start=True))
        self.assertTrue(self.calls[-1][1]['start'])
        self.link.sync_once()
        self.assertEqual(self.calls[-1][1]['acks'], [])
        with self.monitor.lock, self.monitor.db as db:
            self.assertTrue(device_pairs.record(db, self.link.scope, self.event))
        self.link.sync_once()
        self.assertEqual(self.calls[-1][1]['acks'], ['m'])
        self.assertEqual(self.calls[-1][1]['timeout'], 1)
        self.replies['check'] = 200, dict(v=3, ok=True, valid=True, source_instance='wrong',
                                          target_instance=self.local)
        self.assertFalse(self.link.check(self.event))
        self.assertFalse(self.link.online)

    def test_project_unverified_and_stale_event(self):
        self.link.probe = lambda row: dict(state='idle', capabilities=dict(identify=True, read=True, execute=False))
        self.connect()
        self.assertTrue(all(card['state'] == 'idle' for card in self.link.cards))
        self.event['source_instance'] = 'stale'
        self.assertEqual(self.link.sync_once(), [])
        self.event['source_instance'] = 'remote'
        with self.monitor.lock, self.monitor.db as db:
            db.execute('DELETE FROM device_verified_projects WHERE key=?', (self.a,))
        self.assertEqual(self.link.sync_once(), [])
        self.assertFalse(self.link.check(self.event, start=True))
        card = next(c for c in self.link.cards if c['agent_id'] == self.binding['agent_id'])
        self.assertEqual(card['state'], 'unavailable')

    def test_bad_identity_cannot_erase_pairs_or_leak_secrets(self):
        self.connect()
        self.local = 'other-instance'
        self.replies.pop('poll')
        self.assertEqual(self.link.sync_once(), [])
        self.assertFalse(self.link.online)
        with self.monitor.lock:
            self.assertEqual(len(device_pairs.connections(self.monitor.db, self.link.scope)), 1)
        self.replies['open'] = 500, dict(v=3, ok=False, error=self.token)
        self.link.sync_once()
        self.assertNotIn(self.token, self.link.error)
        self.replies['login'] = 401, dict(v=3, ok=False, error=self.password)
        with self.assertRaises(ValueError) as denied:
            self.login()
        self.assertNotIn(self.password, str(denied.exception))

    def test_inconsistent_directory_or_nonfinite_event_cannot_commit(self):
        self.connect()
        for invalid in (dict(pairs=[dict(self.pair, left=dict(device_id='other', agent_id='agent'))]),
                        dict(events=[dict(self.event, expires_at=float('nan'))])):
            def malformed(path, data):
                status, response = self.reply(path, data)
                return status, dict(response, **invalid)

            self.replies['poll'] = malformed
            self.assertEqual(self.link.sync_once(), [])
            self.assertFalse(self.link.online)
            with self.monitor.lock:
                saved, = device_pairs.connections(self.monitor.db, self.link.scope)
                self.assertEqual(saved['peer_device_id'], 'peer')

    def test_expired_then_same_device_relogin(self):
        self.connect()
        scope = self.link.scope
        with self.monitor.lock, self.monitor.db as db:
            device_pairs.set_policy(db, scope, self.a, self.binding['card_revision'], 'allow')
        self.replies['poll'] = 401, dict(v=3, ok=False, error='invalid_credentials')
        self.link.sync_once()
        self.assertIsNone(self.link.scope)
        self.assertFalse(self.link.online)
        self.calls.clear()
        self.link.sync_once()
        self.assertEqual(self.calls, [])
        self.local = 'again'
        self.token = secrets.token_hex(32)
        self.login()
        self.assertEqual(self.link.scope, scope)
        with self.monitor.lock:
            edge, = device_pairs.connections(self.monitor.db, scope)
            self.assertEqual((edge['agent_id'], edge['policy']), (self.binding['agent_id'], 'allow'))
        with patch('link.device_link.time.time', return_value=time.time() + 1000):
            self.link.sync_once()
            self.assertIsNone(self.link.scope)
        self.assertEqual(self.calls[-1][0], 'open')

    def test_device_removed_on_sync_or_login(self):
        for path in ('poll', 'login'):
            self.connect()
            scope = self.link.scope
            old_key = [req['installation_key'] for name, req, _ in self.calls if name == 'login'][-1]
            with self.monitor.lock, self.monitor.db as db:
                device_pairs.set_policy(db, scope, self.a, self.binding['card_revision'], 'allow')
                device_pairs.disconnect(db, scope, 'p1', 'rev-p1')
            self.replies[path] = 401, dict(v=3, ok=False, error='device_removed')
            if path == 'login':
                self.link.request('logout', {})
                with self.assertRaisesRegex(ValueError, 'device_removed'):
                    self.login()
            else:
                self.link.sync_once()
            self.assertIsNone(self.link.scope)
            with self.monitor.lock:
                self.assertFalse(device_pairs.bindings(self.monitor.db, scope))
                self.assertFalse(device_pairs.pending(self.monitor.db, scope))
            self.replies.clear()
            self.device += 'x'
            self.login()
            self.assertNotEqual(self.calls[-2][1]['installation_key'], old_key)
            self.link.sync_once()
            with self.monitor.lock:
                current = device_pairs.bindings(self.monitor.db, self.link.scope)[self.a]
            self.assertNotEqual(current['agent_id'], self.binding['agent_id'])
            self.assertEqual(current['policy'], 'confirm')

    def test_epoch_change_blocks_until_fresh_snapshot(self):
        self.connect()
        self.replies['poll'] = 409, dict(v=3, ok=False, error='stale_instance')
        self.link.sync_once()
        self.assertFalse(self.link.online)
        self.assertFalse(self.link.check(self.event))
        self.local, self.epoch = 'replacement', 'restart'
        self.replies['poll'] = self.delivery
        self.assertEqual(self.link.sync_once(), [])
        self.assertEqual([name for name, *_ in self.calls[-2:]], ['open', 'poll'])
        self.assertEqual((self.link.epoch, self.link.instance_id), ('restart', 'replacement'))
        self.event = dict(self.event, event_id='new', message_id='new', target_instance='replacement')
        self.assertEqual(self.link.sync_once(), [self.event])
        self.assertTrue(self.link.check(self.event))

    def test_stale_peer_never_reopens_local_instance(self):
        self.connect()
        second = pair(dict(self.binding, device_id=self.device), 'p2')
        second['left']['device_id'] = 'third'
        other = dict(message(second, 'third_message'), expires_at=time.time() + 600, source_instance='third_live')

        def peers(path, data):
            code, response = self.delivery(path, data)
            response['devices'].append(dict(device_id='third', name='PC 3', online=True, instance_id='third_live'))
            response['pairs'].append(second)
            return code, response

        self.replies['poll'] = peers
        self.link.sync_once()
        generation = self.link.generation
        self.calls.clear()
        stale = 409, dict(v=3, ok=False, error='stale_instance')
        self.replies['send'] = stale
        outgoing = dict(self.event, source=self.event['target'], target=self.event['source'],
                        source_instance='local', target_instance='remote')
        with self.assertRaisesRegex(ValueError, 'stale_instance'):
            self.link.request('send', dict(event=outgoing))
        self.assertEqual(self.link.generation, generation)
        self.replies['check'] = stale
        self.assertFalse(self.link.check(self.event))
        self.assertEqual(self.link.generation, generation)
        self.assertTrue(self.link.online)
        self.replies['check'] = 200, dict(v=3, ok=True, valid=True, source_instance='third_live',
                                          target_instance='local')
        self.assertTrue(self.link.check(other))
        self.link.sync_once()
        self.assertNotIn('open', [name for name, *_ in self.calls])
        self.assertEqual((self.link.instance_id, self.link.error), ('local', ''))

    def test_reject_unrelated_pair_result_and_unknown_paths(self):
        self.connect()
        self.replies['pairs/add'] = 200, dict(v=3, ok=True, pairs=[self.pair])
        source = dict(self.pair['right'], card_revision=self.binding['card_revision'])
        target = dict(device_id='peer', agent_id='new_agent', card_revision='new')
        with self.assertRaises(ValueError):
            self.link.request('pairs/add', dict(source=source, targets=[target]))
        self.assertFalse(self.link.online)
        for path in ('login', 'open', 'info', 'poll', 'check', 'unknown'):
            with self.assertRaisesRegex(ValueError, 'invalid_request'):
                self.link.request(path, {})

    @unittest.skipUnless(os.environ.get('LINK_CENTER_PYTHON') and os.environ.get('LINK_CENTER_DIR'),
                         '需要独立 Center V3 及其 Python 环境')
    def test_live_center_send_check_and_remove(self):
        # 只通过管道给隔离的 Center 预建测试账号，不将口令带入命令行。
        setup = ('import sys,center,device_store; '
                 'device_store.DeviceStore(sys.argv[1]).create_user("alice", input()); '
                 'center.main(["--device-db",sys.argv[1],"--log-dir",sys.argv[2],"--host","127.0.0.1","--port","0"])')
        process = subprocess.Popen([os.environ['LINK_CENTER_PYTHON'], '-B', '-c', setup,
                                    self.home / 'device.db', self.home], cwd=os.environ['LINK_CENTER_DIR'],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.addCleanup(process.communicate, timeout=5)
        self.addCleanup(process.terminate)
        process.stdin.write(self.password.encode() + b'\n')
        process.stdin.flush()
        line = process.stdout.readline().decode()
        self.assertIn('Authenticated relay v3', line)
        url = 'http://127.0.0.1:' + line.strip().rsplit(':', 1)[1]
        monitor = DesktopMonitor(self.home / 'second')
        monitor.start()
        self.addCleanup(monitor.close)
        monitor.add(monitor.discover()[0]['key'])
        wait_until(lambda: monitor.snapshot()[0]['status'] == 'ready')
        other = DeviceLink(monitor)
        self.addCleanup(other.close)
        real_time = time.time
        for link, skew in ((self.link, -900), (other, 900)):
            link.probe = lambda row: dict(state='idle', capabilities=dict(identify=True, read=True, execute=False))
            # 只模拟 LA 时钟，真实回环 Center 子进程仍用自己的时间。
            with patch('link.device_link.time.time', lambda: real_time() + skew):
                link.login(url, 'alice', self.password, 'PC')
            link.sync_once()
            self.assertTrue(link.online, link.error)

        def endpoint(link):
            card = next(c for c in link.cards if c['device_id'] == link.scope[2])
            return {k: card[k] for k in ('device_id', 'agent_id', 'card_revision')}

        data = dict(source=endpoint(other), targets=[endpoint(self.link)])
        edge, = other.request('pairs/add', data)['pairs']
        self.link.sync_once()
        other.sync_once()
        event = dict(message(edge), expires_at=time.time() + 600, source_instance=other.instance_id,
                     target_instance=self.link.instance_id)
        if event['source']['device_id'] != other.scope[2]:
            event['source'], event['target'] = event['target'], event['source']
        self.assertEqual(other.request('send', dict(event=event)), {'event_id': 'm'})
        self.assertTrue(other.check(event))
        self.assertFalse(other.check(event, start=True))
        self.assertEqual(self.link.sync_once(), [event])
        self.assertTrue(self.link.check(event, start=True))
        sender = Collaboration(monitor, other, Runtime())
        receiver = Collaboration(self.monitor, self.link, Runtime())
        key, = monitor.rows
        with patch('link.collaboration.time', lambda: real_time() + 900):
            mid = sender.send(key, edge['pair_id'], '跨时钟', 'original')
        root, = [item for item in self.link.sync_once() if item['message_id'] == mid]
        self.assertAlmostEqual(root['expires_at'], real_time() + 600, delta=3)
        with patch('link.collaboration.time', lambda: real_time() - 900):
            receiver.receive(root)
            self.assertAlmostEqual(receiver.records[mid]['deadline'], real_time() - 300, delta=3)
            receiver._emit(receiver.records[mid], 'result', '已接收', state='completed')
        with patch('link.collaboration.time', lambda: real_time() + 900):
            for item in other.sync_once():
                self.assertEqual(item['expires_at'], root['expires_at'])
                sender.receive(item)
            self.assertEqual(sender.collect(key, mid)['state'], 'completed')
        self.link.request('devices/remove', dict(device_id=other.scope[2]))
        self.assertFalse(self.link.check(event))
        other.sync_once()
        self.assertIsNone(other.scope)
        self.assertEqual(other.error, 'device_removed')
        # 保留一份已在内存解封的旧身份，独立验证 Center 是否真的撤销了该令牌。
        self.link.close()
        restarted = DeviceLink(self.monitor)
        previous = DeviceLink(self.monitor)
        self.addCleanup(restarted.close)
        self.addCleanup(previous.close)
        self.assertEqual(restarted.request('logout', {}), dict(device_id=previous.scope[2]))
        previous.sync_once()
        self.assertEqual(previous.error, 'invalid_credentials')
        self.assertIsNone(previous.scope)
