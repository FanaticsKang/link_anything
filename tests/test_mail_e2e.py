"""隔离两个设备的数据目录，使用回环 Center、真实路由和原生通讯命令。"""
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from link import cli, mail_store as mail, mail_sync, mail_workspace, peers, sessions
from tests.test_peers import make_user


@unittest.skipUnless(os.environ.get('LINK_CENTER_DIR'), '通过 LINK_CENTER_DIR 指定独立 Center 仓库')
class TestMailE2e(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = dict(os.environ, USERPROFILE=tmp.name, HOME=tmp.name, LINK_WORKSPACE='1',
                        PYTHONUTF8='1', NO_PROXY='127.0.0.1')
        for key in (*sessions.SESSION_ENV.values(), 'LINK_TERMINAL_ID', 'LINK_DATA'):
            self.env.pop(key, None)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            self.port = str(sock.getsockname()[1])
        self.keys = {user: secrets.token_urlsafe(32) for user in ('alice', 'bob')}
        self.users = self.root / 'users.json'
        self.users.write_text(json.dumps(self.keys), encoding='utf-8')
        self.start_center()

    @staticmethod
    def stop(proc):
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=15)

    def spawn(self, root, env, *args):
        log = self.root / (root.name + '.log')
        with log.open('ab') as output:
            proc = subprocess.Popen([sys.executable, '-B', *args], env=env, cwd=root,
                                    stdin=subprocess.DEVNULL, stdout=output, stderr=output)
        self.addCleanup(self.stop, proc)
        return proc

    def wait_for(self, predicate, proc=None):
        deadline = time.monotonic() + 90
        while not (result := predicate()):
            if proc and proc.poll() is not None:
                self.fail(f'进程提前退出，退出码 {proc.returncode}')
            self.assertLess(time.monotonic(), deadline, predicate.__name__)
            time.sleep(.2)
        return result

    def start_center(self):
        center = Path(os.environ['LINK_CENTER_DIR']).resolve() / 'center.py'
        self.center = self.spawn(self.root, self.env, center, '--host', '127.0.0.1', '--port', self.port,
                                 '--users', self.users, '--mail-db', self.root / 'mail.db', '--log-dir', self.root)

        def ready():
            with socket.socket() as sock:
                return sock.connect_ex(('127.0.0.1', int(self.port))) == 0

        self.wait_for(ready, self.center)

    def router(self, store):
        return self.spawn(store.root, dict(self.env, LINK_DATA=str(store.root)), cli.SELF, 'serve')

    def device(self, name, user):
        store, agent = make_user(self.root, name)
        peers.configure(store, 'http://127.0.0.1:' + self.port, self.keys[user])
        mail_sync.publish(store)
        self.configure(store, agent, name, True)
        return store

    def configure(self, store, agent, name, files):
        card = dict(agent_id=agent, name=name, visibility='protected', users=['alice'],
                    direction='both', images=False, files=files)
        mail_workspace.handle(store, '/api/mail_configure', dict(
            agent_id=agent, instance=mail.context(store)['instance'], confirmed=True, card=card))
        mail_sync.publish(store)

    def command(self, store, *args, native_id=None, rejected=False):
        env = dict(self.env, CODEX_THREAD_ID=native_id or 'private-' + store.root.name)
        result = subprocess.run([sys.executable, '-B', cli.SELF, '--data-root', store.root,
                                 'mail', *args, '--json'], cwd=store.root, env=env, capture_output=True, timeout=90)
        self.assertEqual(result.returncode, int(rejected), (result.stdout, result.stderr))
        return json.loads(result.stdout)

    def stored(self, store, mid):
        session = sessions.session_for(store, {'CODEX_THREAD_ID': 'private-' + store.root.name})

        def confirmed():
            item = next(row for row in mail.history(store, session) if row['message_id'] == mid)
            self.assertNotEqual(item['status'], 'rejected', item['reason'])
            return item['status'] == 'stored'

        self.wait_for(confirmed)

    def receive(self, store, expected):
        session = sessions.session_for(store, {'CODEX_THREAD_ID': 'private-' + store.root.name})
        self.wait_for(lambda: mail.inbox(store, session))
        event = self.command(store, 'inbox')['event']
        item, = self.command(store, 'take', '--event', event)['items']
        self.assertEqual(item['message_id'], expected)
        return item

    def test_review_survives_center_restart(self):
        self.review('alice')

    def test_cross_account_review_survives_center_restart(self):
        self.review('bob')

    def review(self, reviewer):
        a = self.device('developer', 'alice')
        b = self.device('reviewer', reviewer)
        self.assertNotEqual(mail.device_id(a), mail.device_id(b))
        sender = self.router(a)
        cid = self.command(a, 'connect', 'reviewer')['connection_id']
        pr = 'fixture/demo PR #17 '
        request = self.command(a, 'send', cid, '--type', 'request', '--body', pr + 'a' * 40)
        request_id = request['message_id']
        self.stored(a, request_id)
        self.stop(sender)
        self.stop(self.center)
        self.start_center()
        # 模拟接收端刚提交本地事务就退出，未向中心确认。路由重启后会再拉取同一条。
        first, = mail_sync.call(b, 'poll', {'timeout': 1})['items']
        self.assertEqual(first['message_id'], request_id)
        self.assertTrue(mail.ingest(b, first))
        self.assertEqual(self.command(b, 'inbox')['items'], [])
        self.router(b)
        item = self.receive(b, request_id)
        self.assertEqual(item['body'], pr + 'a' * 40)
        self.assertIsNone(self.command(b, 'inbox')['event'])
        history = self.command(b, 'history', '--conversation', request['conversation_id'])['items']
        self.assertEqual([row['message_id'] for row in history], [request_id])
        feedback = self.command(b, 'reply', request_id, '--body', 'Fix the boundary check.')
        self.stored(b, feedback['message_id'])

        ticket = sessions.issue_join(a, 'p', 'codex')
        new = sessions.join_session(a, ticket, {'CODEX_THREAD_ID': 'replacement'}, a.root)
        old = sessions.session_for(a, {'CODEX_THREAD_ID': 'private-developer'})
        mail.bind(a, old['agent_id'], new['agent_id'])
        self.assertTrue(self.command(a, 'history', rejected=True)['error'])
        self.assertTrue(self.command(a, 'history', native_id='replacement')['items'][0]['pending_reply'])
        self.router(a)

        def inherited():
            return self.command(a, 'inbox', native_id='replacement')['event']

        event = self.wait_for(inherited)
        reply, = self.command(a, 'take', '--event', event, native_id='replacement')['items']
        self.assertEqual(reply['body'], 'Fix the boundary check.')
        history = self.command(a, 'history', '--conversation', request['conversation_id'],
                               native_id='replacement')['items']
        reply_references = [row['reply_to'] for row in history if row['direction'] == 'in']
        pending_ids = [row['message_id'] for row in history if row['pending_reply']]
        received_ids = [row['message_id'] for row in history if row['direction'] == 'in']
        self.assertEqual(reply_references, [request_id])
        review_id = feedback['message_id']
        self.assertEqual((received_ids, pending_ids), ([review_id], []))
        followup = self.command(a, 'reply', reply['message_id'], '--type', 'request',
                                '--body', pr + 'b' * 40, native_id='replacement')
        revised = self.receive(b, followup['message_id'])
        self.assertEqual((revised['conversation_id'], revised['body']), (request['conversation_id'], pr + 'b' * 40))
        notice = self.command(b, 'reply', revised['message_id'], '--type', 'notify', '--body', 'Approved.')
        self.wait_for(lambda: mail.inbox(a, new))
        event = self.command(a, 'inbox', native_id='replacement')['event']
        result, = self.command(a, 'take', '--event', event, native_id='replacement')['items']
        self.assertEqual((result['kind'], result['message_id']), ('notify', notice['message_id']))
        self.command(a, 'disconnect', cid, native_id='replacement')
        self.assertEqual(self.command(b, 'connections')['connections'], [])

    def test_disconnect_after_claim_does_not_block_other_session(self):
        a = self.device('developer', 'alice')
        b = self.device('reviewer', 'bob')
        ticket = sessions.issue_join(b, 'p', 'codex')
        other = sessions.join_session(b, ticket, {'CODEX_THREAD_ID': 'other'}, b.root)
        self.configure(b, other['agent_id'], 'other', False)
        settings = peers.config(b)
        self.router(a)
        first = self.command(a, 'connect', 'reviewer')['connection_id']
        second = self.command(a, 'connect', 'other')['connection_id']
        mid = self.command(a, 'send', first, '--body', 'One')['message_id']
        self.stored(a, mid)
        mail_sync.exchange(b, settings)
        self.receive(b, mid)
        # 确保本机已领取，但尚未向中心补交领取回执。
        self.command(a, 'disconnect', first)
        next_mid = self.command(a, 'send', second, '--body', 'Two')['message_id']
        self.stored(a, next_mid)
        mail_sync.exchange(b, settings)
        self.assertEqual([row['message_id'] for row in mail.inbox(b, other)], [next_mid])
        self.assertIsNone(self.command(b, 'inbox')['event'])
        self.assertEqual(self.command(b, 'history')['items'][0]['status'], 'claimed')
        restored = self.command(a, 'connect', 'reviewer')['connection_id']
        frozen, = mail_sync.call(a, 'frozen', {})['items']
        mail_sync.call(a, 'restore', dict(sender=frozen['sender'], message_id=mid, connection_id=restored))
        mail_sync.exchange(b, settings)
        self.assertIsNone(self.command(b, 'inbox')['event'])
        self.assertEqual(self.command(b, 'history')['items'][0]['status'], 'taken')

    def test_attachment_requires_manual_restore(self):
        a = self.device('developer', 'alice')
        b = self.device('reviewer', 'bob')
        self.router(a)
        cid = self.command(a, 'connect', 'reviewer')['connection_id']
        path = a.root / 'review.txt'
        path.write_bytes(b'fixture/demo PR #17')
        mid = self.command(a, 'send', cid, '--body', 'Review attachment', '--file', str(path))['message_id']
        self.stored(a, mid)
        agent, = mail_sync.state(b)['agents']
        self.configure(b, agent['agent_id'], 'reviewer', False)
        self.router(b)
        self.wait_for(lambda: mail_sync.call(b, 'frozen', {})['items'])
        self.assertFalse((b.root / 'mail_in').exists())
        self.configure(b, agent['agent_id'], 'reviewer', True)
        item, = mail_sync.call(b, 'frozen', {})['items']
        self.assertEqual(item['message_id'], mid)
        self.assertFalse(self.command(b, 'inbox')['items'])
        mail_workspace.handle(b, '/api/mail_restore', dict(
            instance=mail.context(b)['instance'], confirmed=True, agent_id=agent['agent_id'],
            sender=item['sender'], message_id=mid, connection_id=cid))
        attachment, = self.receive(b, mid)['attachments']
        self.assertEqual(Path(attachment['path']).read_bytes(), path.read_bytes())
