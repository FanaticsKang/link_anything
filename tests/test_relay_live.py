"""仅在指定独立 Center 仓库时运行。所有端口、用户、项目及凭据都是临时的。"""
import json
from concurrent.futures import ThreadPoolExecutor
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from link import native_ask, peers, relaylink, remote_ask
from tests.test_peers import make_user, serve


@unittest.skipUnless(os.environ.get('LINK_CENTER_DIR'), '请通过 LINK_CENTER_DIR 指定独立 Center 仓库')
class TestRelayLive(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.center = Path(os.environ['LINK_CENTER_DIR']) / 'center.py'
        self.users = {name: secrets.token_urlsafe(32) for name in ('alice', 'bob', 'carol')}
        self.path = self.root / 'users.json'
        self.path.write_text(json.dumps(self.users), encoding='utf-8')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            self.port = sock.getsockname()[1]
        self.url = 'http://127.0.0.1:%d' % self.port
        self.a, self.caller = make_user(self.root, 'alice')
        self.b, self.target = make_user(self.root, 'bob', 'claude')
        self.c, _ = make_user(self.root, 'carol', 'dsh')
        for store, user in ((self.a, 'alice'), (self.b, 'bob'), (self.c, 'carol')):
            peers.configure(store, self.url, self.users[user])
        serve(self.b, self.target)
        self.start_center()
        self.addCleanup(self.stop_center)

    def start_center(self):
        self.proc = subprocess.Popen(
            [sys.executable, '-B', str(self.center), '--host', '127.0.0.1', '--port', str(self.port),
             '--users', str(self.path), '--log-dir', str(self.root)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        line = self.proc.stdout.readline()
        self.assertIn(b'Authenticated', line, line)

    def stop_center(self):
        self.proc.terminate()
        self.proc.communicate(timeout=5)

    def sync(self, *stores):
        for store in stores:
            relaylink.exchange(store, peers.config(store), 0)

    def test_restart_resends_only_unconfirmed_answer(self):
        self.sync(self.b, self.a, self.c)
        self.assertEqual(peers.directory(self.c), [])
        self.assertEqual(peers.directory(self.b), [])
        self.assertEqual(peers.directory(self.a)[0]['owner_id'], 'bob')
        sent = native_ask.ask(self.a, self.caller, 'extrinsics', '坐标变换？', to=self.target)
        self.sync(self.a)
        self.assertEqual(native_ask.summary(self.a)[0]['status'], 'sending')
        self.sync(self.b, self.a)
        self.assertEqual(native_ask.summary(self.a)[0]['status'], 'queued')
        q = native_ask.take_one(self.b, self.target)
        self.assertEqual(q['body'], '坐标变换？')
        self.sync(self.b, self.a)
        self.assertEqual(native_ask.summary(self.a)[0]['status'], 'processing')
        native_ask.answer(self.b, self.target, q['id'], '雷达\n到相机')
        self.sync(self.b)
        # 直接用独立收件协议等待，跨越中转站重启。
        with ThreadPoolExecutor(max_workers=1) as pool:
            reply = pool.submit(native_ask.collect, self.a, self.caller, sent['ask'], 15)
            self.stop_center()
            self.start_center()
            self.assertFalse(reply.done())
            self.assertEqual(remote_ask.pending(self.a), [])
            self.assertEqual([i['kind'] for i in remote_ask.pending(self.b)], ['answer'])
            self.sync(self.a, self.b, self.a, self.b)
            self.assertEqual(remote_ask.pending(self.b), [])
            self.assertEqual(len(native_ask.summary(self.b)), 1)
            result = reply.result(timeout=15)
        self.assertEqual(result['answer'], '雷达\n到相机')
        followup = native_ask.ask(self.a, self.caller, 'extrinsics', '平移单位？',
                                  conversation=sent['conversation_id'])
        self.sync(self.a, self.b)
        second = native_ask.take_one(self.b, self.target)
        self.assertEqual((second['body'], second['conversation_id']), ('平移单位？', sent['conversation_id']))
        self.assertNotEqual(followup['id'], sent['id'])

    def test_supervisor_logout_and_auth_failure(self):
        supervisor = relaylink.Supervisor(self.b)
        supervisor.start()
        try:
            deadline = time.monotonic() + 10
            while not peers.state(self.b)['connected'] and time.monotonic() < deadline:
                time.sleep(0.05)
            self.sync(self.a)
            self.assertEqual(len(peers.directory(self.a)), 1)
        finally:
            supervisor.stop()
        self.sync(self.a)
        self.assertEqual(peers.directory(self.a), [])
        self.assertFalse(peers.state(self.b)['connected'])
        peers.configure(self.c, self.url, secrets.token_urlsafe(32))
        with self.assertRaises(ValueError):
            self.sync(self.c)
        self.assertFalse(peers.state(self.c)['connected'])
