"""双工作台、独立凭据及真实 Center。只有客户端模型用合成会话代替。"""
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

from link import ui
from tests.test_consult_cli import invocation
from tests.test_desktop_consultation import wait_until
from tests.test_transcript import DesktopFiles, SID, lines

OPENSSL = shutil.which('openssl') or shutil.which(r'C:\Program Files\Git\usr\bin\openssl.exe')


@unittest.skipUnless(os.environ.get('LINK_CENTER_DIR'), '请指定独立的 Center V2')
class TestConsultLive(DesktopFiles):
    def setUp(self):
        super().setUp()
        self.codex()
        self.file.write_bytes(lines(self.header))
        self.users = {u: secrets.token_urlsafe(32) for u in ('alice', 'bob', 'carol')}
        users = self.home / 'users.json'
        users.write_text(json.dumps(self.users), encoding='utf-8')
        self.users_file = users
        self.enterContext(patch('link.consult_runtime.supported', return_value=True))
        self.enterContext(patch('link.consult_runtime.can_serve', return_value=True))

    def start_center(self, *tls):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        proc = subprocess.Popen(
            [sys.executable, '-B', str(Path(os.environ['LINK_CENTER_DIR']) / 'center.py'),
             '--users', self.users_file, '--host', '127.0.0.1', '--port', str(port), '--log-dir', self.home, *tls],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.addCleanup(proc.communicate, timeout=5)
        self.addCleanup(proc.terminate)
        self.assertIn(b'Authenticated', proc.stdout.readline())
        self.url = ('https' if tls else 'http') + f'://127.0.0.1:{port}'

    def device(self, user):
        server = self.enterContext(ui.make_server(self.home / user))
        threading.Thread(target=server.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(server.shutdown)
        row, = server.monitor.discover()
        server.monitor.add(row['key'])
        wait_until(lambda: server.monitor.snapshot()[0]['status'] == 'ready')
        qa = server.consultation
        qa.handle('qa_configure', dict(url=self.url, token=self.users[user], connection=''))
        wait_until(lambda: qa.handle('qa_state', {})['connected'])
        prior = dict(previous_revision='', connection=qa.handle('qa_state', {})['connection'])
        if user == 'bob':
            qa.handle('qa_bind', dict(**prior, key=row['key'], role='serving', users=['alice'],
                                      name='相机', description='测试接口', capabilities=['frame']))
        else:
            qa.handle('qa_bind', dict(**prior, key=row['key'], role='private'))
        return qa

    def invoke(self, user, *args, ok=True):
        with self.file.open('ab') as stream:
            stream.write(invocation('python -m link.cli consult ' + ' '.join(args), secrets.token_hex(16)))
        env = dict(os.environ, LINK_DATA=str(self.home / user), CODEX_THREAD_ID=SID,
                   DSH_SESSION_ID='', CLAUDE_CODE_SESSION_ID='', PYTHONUTF8='1')
        path = Path(__file__).resolve().parents[1] / 'link' / 'cli.py'
        proc = subprocess.run([sys.executable, '-B', path, 'consult', *args],
                              env=env, cwd=self.root, capture_output=True, timeout=18)
        self.assertEqual(proc.returncode, 0 if ok else 1, (proc.stdout, proc.stderr))
        return [json.loads(line) for line in proc.stdout.decode().splitlines()]

    def test_roundtrip(self):
        self.start_center()
        self.roundtrip()

    @unittest.skipUnless(OPENSSL, '生成临时证书需要 OpenSSL')
    def test_https_roundtrip(self):
        from link import relaylink
        cert, key = self.home / 'test.pem', self.home / 'key.pem'
        subprocess.run([OPENSSL, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=localhost', '-addext', 'subjectAltName=IP:127.0.0.1',
                        '-keyout', key, '-out', cert], capture_output=True, check=True)
        self.start_center('--cert', cert, '--key', key)
        settings = dict(url=self.url, instance='untrusted', token=self.users['alice'])
        with self.assertRaises(ssl.SSLCertVerificationError):
            relaylink._post(None, settings, 'poll', dict(agents=[], timeout=0))
        # 只在此次测试进程内信任临时证书，不修改系统证书库。
        self.enterContext(patch.dict(os.environ, SSL_CERT_FILE=str(cert)))
        self.roundtrip()

    def roundtrip(self):
        calls = []
        notified = threading.Event()
        state = self.enterContext(patch('link.consult_runtime.state', return_value='closed'))

        def answer(row, body, resume, valid, started):
            started()
            calls.append((body, resume, valid()))
            return 'camera.read()' if resume else 'ms'

        self.enterContext(patch('link.consult_runtime.answer', side_effect=answer))
        target = self.device('bob')
        target.notify = notified.set
        self.device('alice')
        self.device('carol')
        agent, = wait_until(lambda: self.invoke('alice', 'discover', '相机')[0]['agents'])
        self.assertEqual(self.invoke('carol', 'discover')[0]['agents'], [])
        query = ['ask', agent['agent_id'], '--cap', 'frame', '--body', '接口名称？', '--timeout', '0']
        self.assertEqual(self.invoke('carol', *query, ok=False)[0]['error'], 'discover_again')
        result, = self.invoke('alice', *query)
        self.assertTrue(notified.wait(7))
        pending, = target.handle('qa_state', {})['pending']
        collect = ['collect', result['id'], '--timeout', '0']
        wait_until(lambda: self.invoke('alice', *collect)[0]['status'] == 'waiting_confirmation')
        self.assertEqual(calls, [])
        target.handle('qa_decide', dict(id=pending['id'], decision='resume'))
        reply = self.invoke('alice', 'collect', result['id'], '--timeout', '12')[-1]
        self.assertEqual(reply['answer'], 'camera.read()')
        self.assertEqual(self.invoke('alice', *collect)[0]['status'], 'collected')
        state.return_value = 'idle'
        follow = self.invoke('alice', *query[:4], '--body', '单位？', '--conversation',
                             reply['conversation'], '--timeout', '12')
        self.assertEqual(follow[-1]['answer'], 'ms')
        self.assertEqual(calls, [('接口名称？', True, True), ('单位？', False, True)])
        card, = target.handle('qa_state', {})['bindings']
        target.handle('qa_remove', dict(key=card['key'], revision=card['revision'], archive=False))
        wait_until(lambda: not self.invoke('alice', 'discover')[0]['agents'])
        self.assertEqual(self.invoke('alice', *query, ok=False)[0]['error'], 'discover_again')
        for folder in ('alice', 'bob'):
            self.assertFalse(any('接口名称？'.encode() in p.read_bytes()
                                 for p in (self.home / folder).rglob('*.json')))
